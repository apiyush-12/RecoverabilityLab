import type { ReactNode } from 'react'
import { cn } from './cn'

/** Page title row: one compact heading, an optional description and actions. */
export function PageHeader({
  title,
  description,
  actions,
}: {
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
}) {
  return (
    <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <h1>{title}</h1>
        {description && (
          <p className="mt-1 max-w-[80ch] text-sm text-muted-foreground">{description}</p>
        )}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

/** A bordered region with a title bar. Used sparingly, for real groupings. */
export function Section({
  title,
  description,
  actions,
  children,
  className,
  flush = false,
}: {
  title?: ReactNode
  description?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  flush?: boolean
}) {
  return (
    <section className={cn('mb-4 rounded-md border border-border bg-surface', className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
          <div>
            {title && <h2 className="m-0 text-sm font-semibold">{title}</h2>}
            {description && <p className="m-0 text-xs text-muted-foreground">{description}</p>}
          </div>
          {actions && <div className="flex items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={flush ? '' : 'p-4'}>{children}</div>
    </section>
  )
}

export interface StatItem {
  label: string
  value: ReactNode
  hint?: ReactNode
  tone?: 'ok' | 'warn' | 'bad' | 'info' | 'muted'
}

const TONE: Record<NonNullable<StatItem['tone']>, string> = {
  ok: 'text-ok',
  warn: 'text-warn',
  bad: 'text-bad',
  info: 'text-info',
  muted: 'text-muted-foreground',
}

/** A strip of key figures. Values always come from the API. */
export function StatStrip({ items }: { items: StatItem[] }) {
  return (
    <div className="mb-4 grid grid-cols-2 overflow-hidden rounded-md border border-border bg-surface sm:grid-cols-3 lg:grid-cols-6">
      {items.map((item) => (
        <div key={item.label} className="border-b border-r border-border px-4 py-3 last:border-r-0">
          <div className="text-xs uppercase tracking-wide text-muted-foreground">{item.label}</div>
          <div className={cn('mt-1 text-lg font-semibold tabular-nums', item.tone && TONE[item.tone])}>
            {item.value}
          </div>
          {item.hint && <div className="text-xs text-muted-foreground">{item.hint}</div>}
        </div>
      ))}
    </div>
  )
}

export function Pill({
  tone = 'muted',
  children,
  title,
}: {
  tone?: 'ok' | 'warn' | 'bad' | 'info' | 'muted'
  children: ReactNode
  title?: string
}) {
  return (
    <span className={`badge badge-${tone}`} title={title}>
      {children}
    </span>
  )
}

/** A labelled field wrapper so every input has an accessible label. */
export function Field({
  label,
  htmlFor,
  children,
  hint,
}: {
  label: string
  htmlFor?: string
  children: ReactNode
  hint?: ReactNode
}) {
  return (
    <label htmlFor={htmlFor} className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">
      {label}
      {children}
      {hint && <span className="font-normal">{hint}</span>}
    </label>
  )
}
