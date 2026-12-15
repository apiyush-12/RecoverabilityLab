import type { OverallStatus, ServiceStatus } from '../api/types'

export function StatusBadge({ status }: { status: ServiceStatus | OverallStatus | string }) {
  const normalized = status.toLowerCase()
  const kind =
    normalized === 'healthy'
      ? 'ok'
      : normalized === 'degraded'
        ? 'warn'
        : normalized === 'unknown'
          ? 'muted'
          : 'bad'
  return <span className={`badge badge-${kind}`}>{status}</span>
}
