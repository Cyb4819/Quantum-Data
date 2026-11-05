import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes.ai import _fallback_postgres_sql, _normalize_schema
from app.main import app


def test_normalize_schema_from_metadata_extraction_response():
    extracted_schema = [
        {
            "sourceName": "postgresql",
            "tablesList": [
                {
                    "tableName": "customers",
                    "tableType": "TABLE",
                    "columns": [
                        {"columnName": "email", "dataType": "varchar"},
                    ],
                }
            ],
        }
    ]

    schema = _normalize_schema(extracted_schema)

    assert list(schema) == ["customers"]
    assert schema["customers"]["columns"][0]["columnName"] == "email"
    assert _fallback_postgres_sql(schema, "Show client information") == (
        'SELECT * FROM "customers" LIMIT 100'
    )


def test_postgres_fallback_qualifies_extracted_schema():
    schema = {
        "customers": {
            "schemaName": "public",
            "tableName": "customers",
            "columns": [],
        }
    }

    assert _fallback_postgres_sql(schema, "Show customer information") == (
        'SELECT * FROM "public"."customers" LIMIT 100'
    )


def test_normalize_schema_preserves_already_normalized_schema():
    schema = {"customers": {"columns": [{"columnName": "email"}]}}

    assert _normalize_schema(schema) == schema


@pytest.mark.parametrize(
    ("db_type", "pipeline_method"),
    [
        ("postgresql", "analyze_postgresql_request"),
        ("mysql", "analyze_request"),
        ("mongodb", "analyze_mongodb_request"),
    ],
)
def test_ai_endpoint_passes_extracted_tables_to_provider_pipeline(
    monkeypatch, db_type, pipeline_method
):
    class SchemaAwarePipeline:
        async def analyze_postgresql_request(self, schema, conversation):
            return self._check_schema(schema, conversation)

        async def analyze_request(self, schema, conversation):
            return self._check_schema(schema, conversation)

        async def analyze_mongodb_request(self, schema, conversation):
            return self._check_schema(schema, conversation)

        @staticmethod
        def _check_schema(schema, conversation):
            assert "customers" in schema
            assert schema["customers"]["columns"][0]["columnName"] == "email"
            assert "qa.client@example.invalid" in conversation
            return json.dumps(
                {"intent": "SCHEMA", "sql": None, "response": "Schema received"}
            )

    monkeypatch.setattr("app.api.routes.ai.LangChainPipeline", SchemaAwarePipeline)

    response = TestClient(app).post(
        "/api/ai/query",
        json={
            "messages": [
                {
                    "role": "user",
                    "content": "Info about client with email: qa.client@example.invalid",
                }
            ],
            "schema": [
                {
                    "sourceName": db_type,
                    "tablesList": [
                        {
                            "tableName": "customers",
                            "columns": [{"columnName": "email"}],
                        }
                    ],
                }
            ],
            "db_type": db_type,
            "execute_query": False,
        },
    )

    assert response.status_code == 200
    assert response.json()["response"] == "Schema received"


def test_mongodb_named_customer_uses_latest_question_and_exact_filter(monkeypatch):
    observed = {}

    class FakePipeline:
        async def analyze_mongodb_request(self, schema, user_message):
            observed["prompt_question"] = user_message
            return json.dumps(
                {
                    "intent": "QUERY",
                    "collection": "customers",
                    "filter": {"firstName": "Parker"},
                    "response": "Fetching information for customer with first name Parker",
                }
            )

    monkeypatch.setattr("app.api.routes.ai.LangChainPipeline", FakePipeline)
    latest = "Show me info about customer named Latasha"

    response = TestClient(app).post(
        "/api/ai/query",
        json={
            "messages": [
                {"role": "user", "content": "Show customer Parker"},
                {"role": "assistant", "content": "Parker is listed"},
                {"role": "user", "content": latest},
            ],
            "schema": [
                {
                    "tablesList": [
                        {
                            "tableName": "customers",
                            "columns": [{"columnName": "firstName"}],
                        }
                    ]
                }
            ],
            "db_type": "mongodb",
            "database": "test",
            "execute_query": False,
        },
    )

    assert response.status_code == 200
    assert observed["prompt_question"] == latest
    assert response.json()["collection"] == "customers"
    assert response.json()["filter"] == {
        "$or": [{"firstName": {"$regex": "^Latasha$", "$options": "i"}}]
    }
    assert response.json()["response"] == (
        "Fetching information for customer named Latasha."
    )


def test_postgresql_prepares_fallback_sql_when_spring_will_execute(monkeypatch):
    class QueryPipeline:
        async def analyze_postgresql_request(self, schema, conversation):
            return json.dumps(
                {"intent": "QUERY", "sql": None, "response": "Fetching rows"}
            )

    monkeypatch.setattr("app.api.routes.ai.LangChainPipeline", QueryPipeline)

    response = TestClient(app).post(
        "/api/ai/query",
        json={
            "messages": [{"role": "user", "content": "Show customers"}],
            "schema": [
                {
                    "tablesList": [
                        {
                            "schemaName": "public",
                            "tableName": "customers",
                            "columns": [],
                        }
                    ]
                }
            ],
            "db_type": "postgresql",
            "execute_query": False,
        },
    )

    assert response.status_code == 200
    assert response.json()["sql"] == (
        'SELECT * FROM "public"."customers" LIMIT 100'
    )


def test_postgresql_empty_schema_returns_actionable_400():
    response = TestClient(app).post(
        "/api/ai/query",
        json={
            "messages": [
                {
                    "role": "user",
                    "content": "Info about client with email: qa.client@example.invalid",
                }
            ],
            "schema": [{"sourceName": "postgresql", "tablesList": []}],
            "db_type": "postgresql",
        },
    )

    assert response.status_code == 400
    assert "No PostgreSQL tables were found" in response.json()["detail"]


def test_ai_provider_rate_limit_is_returned_as_429(monkeypatch):
    class RateLimitedPipeline:
        async def analyze_postgresql_request(self, schema, conversation):
            request = httpx.Request(
                "POST", "https://api.groq.com/openai/v1/chat/completions"
            )
            response = httpx.Response(429, request=request)
            raise httpx.HTTPStatusError(
                "Too Many Requests", request=request, response=response
            )

    monkeypatch.setattr("app.api.routes.ai.LangChainPipeline", RateLimitedPipeline)

    response = TestClient(app).post(
        "/api/ai/query",
        json={
            "messages": [{"role": "user", "content": "Show client information"}],
            "schema": {"customers": {"columns": []}},
            "db_type": "postgresql",
        },
    )

    assert response.status_code == 429
    assert response.json()["detail"] == (
        "AI provider rate limit reached. Please wait and try again."
    )


def test_ai_provider_authentication_error_is_actionable(monkeypatch):
    class AuthenticationFailurePipeline:
        async def analyze_postgresql_request(self, schema, conversation):
            request = httpx.Request(
                "POST", "https://api.groq.com/openai/v1/chat/completions"
            )
            response = httpx.Response(401, request=request)
            raise httpx.HTTPStatusError(
                "Unauthorized", request=request, response=response
            )

    monkeypatch.setattr(
        "app.api.routes.ai.LangChainPipeline", AuthenticationFailurePipeline
    )
    response = TestClient(app).post(
        "/api/ai/query",
        json={
            "messages": [{"role": "user", "content": "Show customers"}],
            "schema": {"customers": {"columns": []}},
            "db_type": "postgresql",
            "execute_query": False,
        },
    )

    assert response.status_code == 502
    assert "Check GROQ_API_KEY" in response.json()["detail"]


@pytest.mark.asyncio
async def test_groq_json_mode_requests_json_response(monkeypatch):
    from app.ai.groq_client import GroqClient

    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": '{"intent":"QUERY"}'}}]}

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, headers, json):
            captured.update(json)
            return FakeResponse()

    monkeypatch.setattr("app.ai.groq_client.httpx.AsyncClient", FakeAsyncClient)

    await GroqClient(api_key="test-key").generate_summary("Return JSON", json_mode=True)

    assert captured["response_format"] == {"type": "json_object"}
