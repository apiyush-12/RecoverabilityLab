import { AlertTriangle, CheckCircle2, Inbox, Loader2, RotateCw } from 'lucide-react'
import type { ReactNode } from 'react'
import { Button } from './ui/button'

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <p className="state state-loading flex items-center gap-2" role="status">
      <Loader2 className="size-4 animate-spin" aria-hidden /> {label}
    </p>
  )
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="state state-error flex items-start gap-2" role="alert">
      <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="flex-1">
        <p className="m-0">{message}</p>
      </div>
      {onRetry && (
        <Button size="sm" onClick={onRetry}>
          <RotateCw className="size-3.5" aria-hidden /> Retry
        </Button>
      )}
    </div>
  )
}

export function EmptyState({ message, children }: { message: string; children?: ReactNode }) {
  return (
    <div className="state state-empty flex items-start gap-2">
      <Inbox className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div>
        <p className="m-0">{message}</p>
        {children}
      </div>
    </div>
  )
}

export function SuccessState({ children }: { children: ReactNode }) {
  return (
    <div className="state state-success flex items-start gap-2" role="status">
      <CheckCircle2 className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div>{children}</div>
    </div>
  )
}
