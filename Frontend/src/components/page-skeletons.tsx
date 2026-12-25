import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";

/**
 * Skeleton screens shown by each route's loading.tsx while the server
 * fetches data, so tab switches give immediate visual feedback instead
 * of leaving the previous page on screen.
 */

function PageHeading({ title }: { title: string }) {
  return (
    <div className="flex items-center justify-between">
      <div className="space-y-2">
        <h1 className="text-3xl font-bold font-headline tracking-tight">
          {title}
        </h1>
        <Skeleton className="h-4 w-56" />
      </div>
      <Skeleton className="h-10 w-32" />
    </div>
  );
}

function TableSkeleton({ rows = 8 }: { rows?: number }) {
  return (
    <Card>
      <CardContent className="space-y-3 p-4">
        <Skeleton className="h-9 w-full" />
        {Array.from({ length: rows }).map((_, index) => (
          <div key={index} className="flex items-center gap-4">
            <Skeleton className="h-5 w-24" />
            <Skeleton className="h-5 flex-1" />
            <Skeleton className="h-5 w-20" />
            <Skeleton className="h-5 w-24" />
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

export function TablePageSkeleton({ title }: { title: string }) {
  return (
    <div className="flex flex-col gap-8" aria-busy="true">
      <span className="sr-only">Loading {title}…</span>
      <PageHeading title={title} />
      <Skeleton className="h-10 w-full" />
      <TableSkeleton />
    </div>
  );
}

export function DashboardSkeleton() {
  return (
    <div className="flex flex-col gap-8" aria-busy="true">
      <span className="sr-only">Loading Dashboard…</span>
      <PageHeading title="Dashboard" />
      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {Array.from({ length: 4 }).map((_, index) => (
          <Card key={index}>
            <CardContent className="space-y-3 p-6">
              <Skeleton className="h-4 w-28" />
              <Skeleton className="h-8 w-36" />
              <Skeleton className="h-3 w-24" />
            </CardContent>
          </Card>
        ))}
      </div>
      <TableSkeleton rows={6} />
    </div>
  );
}

export function InvoiceFormSkeleton({ title = "New Invoice" }: { title?: string }) {
  return (
    <div className="flex flex-col gap-8" aria-busy="true">
      <span className="sr-only">Loading {title}…</span>
      <PageHeading title={title} />
      <Card>
        <CardContent className="space-y-6 p-6">
          <div className="grid gap-4 md:grid-cols-2">
            <Skeleton className="h-10 w-full" />
            <Skeleton className="h-10 w-full" />
          </div>
          {Array.from({ length: 4 }).map((_, index) => (
            <div key={index} className="flex items-center gap-4">
              <Skeleton className="h-10 flex-1" />
              <Skeleton className="h-10 w-24" />
              <Skeleton className="h-10 w-32" />
              <Skeleton className="h-10 w-28" />
            </div>
          ))}
          <div className="flex justify-end gap-3">
            <Skeleton className="h-10 w-28" />
            <Skeleton className="h-10 w-36" />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

export function InvoiceDetailSkeleton() {
  return (
    <div className="flex flex-col gap-8" aria-busy="true">
      <span className="sr-only">Loading invoice…</span>
      <PageHeading title="Invoice" />
      <Card>
        <CardContent className="space-y-6 p-6">
          <div className="flex items-start justify-between">
            <div className="space-y-2">
              <Skeleton className="h-6 w-44" />
              <Skeleton className="h-4 w-32" />
            </div>
            <Skeleton className="h-8 w-28" />
          </div>
          <TableSkeleton rows={5} />
          <div className="flex justify-end">
            <Skeleton className="h-6 w-48" />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
