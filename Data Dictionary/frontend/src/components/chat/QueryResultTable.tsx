"use client";

import { AgGridReact } from "ag-grid-react";
import type { ColDef } from "ag-grid-community";
import {
  ModuleRegistry,
  ClientSideRowModelModule,
  PaginationModule,
  themeQuartz,
  colorSchemeDark,
  colorSchemeLight,
} from "ag-grid-community";
import { useTheme } from "next-themes";
import { useMemo } from "react";

ModuleRegistry.registerModules([ClientSideRowModelModule, PaginationModule]);

interface QueryResultTableProps {
  results: Record<string, unknown>[];
}

export default function QueryResultTable({ results }: QueryResultTableProps) {
  const { resolvedTheme } = useTheme();
  const theme = useMemo(
    () =>
      themeQuartz.withPart(
        resolvedTheme === "dark" ? colorSchemeDark : colorSchemeLight,
      ),
    [resolvedTheme],
  );
  const columnDefs = useMemo<ColDef[]>(
    () =>
      Object.keys(results?.[0] ?? {}).map((key) => ({
        field: key,
        headerName: key
          .replace(/_/g, " ")
          .replace(/\b\w/g, (c) => c.toUpperCase()),
      })),
    [results],
  );

  if (!results?.length) {
    return null;
  }

  return (
    <AgGridReact
      key={resolvedTheme}
      rowData={results}
      columnDefs={columnDefs}
      defaultColDef={{
        sortable: true,
        filter: true,
        resizable: true,
      }}
      domLayout="autoHeight"
      pagination={true}
      paginationPageSize={10}
      theme={theme}
    />
  );
}
