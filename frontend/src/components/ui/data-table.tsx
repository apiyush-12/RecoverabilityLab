import {
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from '@tanstack/react-table'
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, Search } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Button } from './button'
import { cn } from './cn'

export interface DataTableProps<T> {
  data: T[]
  columns: ColumnDef<T, unknown>[]
  /** Placeholder for the free-text search box; omit to hide search. */
  searchPlaceholder?: string
  toolbar?: ReactNode
  empty?: ReactNode
  pageSize?: number
  getRowId?: (row: T) => string
  rowClassName?: (row: T) => string | undefined
}

/**
 * Compact operational table: sortable headers, free-text search across
 * visible columns, client-side pagination. Data is whatever the caller
 * fetched from the API; the table adds nothing of its own.
 */
export function DataTable<T>({
  data,
  columns,
  searchPlaceholder,
  toolbar,
  empty,
  pageSize = 25,
  getRowId,
  rowClassName,
}: DataTableProps<T>) {
  const [sorting, setSorting] = useState<SortingState>([])
  const [globalFilter, setGlobalFilter] = useState('')
  const table = useReactTable({
    data,
    columns,
    state: { sorting, globalFilter },
    onSortingChange: setSorting,
    onGlobalFilterChange: setGlobalFilter,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    getRowId,
    initialState: { pagination: { pageSize } },
  })
  const rows = table.getRowModel().rows
  const filteredCount = table.getFilteredRowModel().rows.length

  return (
    <div className="mb-4">
      {(searchPlaceholder || toolbar) && (
        <div className="mb-2 flex flex-wrap items-center gap-2">
          {searchPlaceholder && (
            <div className="relative">
              <Search
                className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground"
                aria-hidden
              />
              <input
                aria-label={searchPlaceholder}
                placeholder={searchPlaceholder}
                value={globalFilter}
                onChange={(event) => setGlobalFilter(event.target.value)}
                className="w-64 pl-7!"
              />
            </div>
          )}
          {toolbar}
          <span className="ml-auto text-xs text-muted-foreground">
            {filteredCount} of {data.length} row(s)
          </span>
        </div>
      )}
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="mb-0! border-0!">
          <thead>
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {group.headers.map((header) => {
                  const sortable = header.column.getCanSort()
                  const direction = header.column.getIsSorted()
                  return (
                    <th key={header.id} aria-sort={
                      direction === 'asc' ? 'ascending' : direction === 'desc' ? 'descending' : undefined
                    }>
                      {header.isPlaceholder ? null : sortable ? (
                        <button
                          data-ui="sort"
                          type="button"
                          onClick={header.column.getToggleSortingHandler()}
                          className="inline-flex items-center gap-1 uppercase tracking-wide hover:text-foreground"
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                          {direction === 'asc' ? (
                            <ArrowUp className="size-3" aria-hidden />
                          ) : direction === 'desc' ? (
                            <ArrowDown className="size-3" aria-hidden />
                          ) : (
                            <ArrowUpDown className="size-3 opacity-40" aria-hidden />
                          )}
                        </button>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </th>
                  )
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={columns.length} className="py-6 text-center text-muted-foreground">
                  {empty ?? 'No rows.'}
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr key={row.id} className={cn(rowClassName?.(row.original))}>
                  {row.getVisibleCells().map((cell) => (
                    <td key={cell.id}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      {table.getPageCount() > 1 && (
        <div className="mt-2 flex items-center justify-end gap-2 text-xs text-muted-foreground">
          Page {table.getState().pagination.pageIndex + 1} of {table.getPageCount()}
          <Button size="icon" variant="ghost" aria-label="Previous page"
                  onClick={() => table.previousPage()} disabled={!table.getCanPreviousPage()}>
            <ChevronLeft className="size-4" />
          </Button>
          <Button size="icon" variant="ghost" aria-label="Next page"
                  onClick={() => table.nextPage()} disabled={!table.getCanNextPage()}>
            <ChevronRight className="size-4" />
          </Button>
        </div>
      )}
    </div>
  )
}
