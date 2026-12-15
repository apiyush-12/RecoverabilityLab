import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  getRecoveryEnvironment,
  getVerificationStatistics,
  listApplications,
  listVerifications,
} from '../api/controlPlane'
import type {
  Application,
  RecoveryEnvironment,
  VerificationRunListItem,
  VerificationRunStatus,
  VerificationStatistics,
} from '../api/types'
import { formatDuration, formatTimestamp } from '../components/format'
import { EmptyState, ErrorState, Loading } from '../components/States'
import { RunStatusBadge } from '../components/VerificationBadge'

const STATUS_FILTERS: (VerificationRunStatus | 'ALL')[] = [
  'ALL',
  'QUEUED',
  'RUNNING',
  'PASSED',
  'FAILED',
  'ERROR',
  'INTERRUPTED',
]
const POLL_INTERVAL_MS = 3000

export function VerificationsPage() {
  const [applications, setApplications] = useState<Application[]>([])
  const [selectedApp, setSelectedApp] = useState<string>('')
  const [statusFilter, setStatusFilter] = useState<VerificationRunStatus | 'ALL'>('ALL')
  const [runs, setRuns] = useState<VerificationRunListItem[]>([])
  const [stats, setStats] = useState<VerificationStatistics | null>(null)
  const [environment, setEnvironment] = useState<RecoveryEnvironment | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const loadRuns = useCallback(
    async (showSpinner = true) => {
      if (showSpinner) setLoading(true)
      setError(null)
      try {
        const [items, statistics] = await Promise.all([
          listVerifications({
            applicationId: selectedApp || undefined,
            status: statusFilter === 'ALL' ? undefined : statusFilter,
          }),
          getVerificationStatistics(),
        ])
        setRuns(items)
        setStats(statistics)
      } catch (err) {
        setError((err as Error).message)
      } finally {
        setLoading(false)
      }
    },
    [selectedApp, statusFilter],
  )

  useEffect(() => {
    void listApplications()
      .then(setApplications)
      .catch((err: Error) => setError(err.message))
  }, [])

  useEffect(() => {
    void loadRuns()
  }, [loadRuns])

  useEffect(() => {
    // The environment check reaches the worker, so it is requested
    // separately: an unavailable lab must not blank out the run history.
    void getRecoveryEnvironment()
      .then(setEnvironment)
      .catch(() => setEnvironment(null))
  }, [])

  const hasActive = runs.some((run) => run.status === 'QUEUED' || run.status === 'RUNNING')
  useEffect(() => {
    if (!hasActive) return
    const timer = window.setInterval(() => void loadRuns(false), POLL_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [hasActive, loadRuns])

  return (
    <section>
      <div className="page-header">
        <div>
          <h1>Verification runs</h1>
          <p className="page-sub">
            Each run restores one backup into an isolated recovery environment and
            validates it. PASSED and FAILED are findings about the backup; ERROR and
            INTERRUPTED mean the verification environment failed, not the backup. Amber failure
            categories are infrastructure problems (inconclusive), red ones are findings about the backup.
          </p>
        </div>
        <button type="button" onClick={() => void loadRuns()} disabled={loading}>
          {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      {environment && !environment.available && (
        <p className="environment-note">{environment.detail}</p>
      )}

      {stats && (
        <div className="summary-row">
          <div>
            <span className="summary-label">Backups</span>
            <strong>{stats.backups_total}</strong>
          </div>
          <div>
            <span className="summary-label">Verified</span>
            <strong>{stats.backups_by_readiness.VERIFIED ?? 0}</strong>
          </div>
          <div>
            <span className="summary-label">Failed verification</span>
            <strong>{stats.backups_by_readiness.VERIFICATION_FAILED ?? 0}</strong>
          </div>
          <div>
            {/* Reported apart from failures: a lab outage is not a bad backup. */}
            <span className="summary-label">Inconclusive</span>
            <strong>{stats.backups_by_readiness.INCONCLUSIVE ?? 0}</strong>
          </div>
          <div>
            <span className="summary-label">Never tested</span>
            <strong>{stats.untested_count}</strong>
          </div>
          <div>
            <span className="summary-label">Mean recovery time</span>
            <strong>{formatDuration(stats.average_recovery_time_seconds)}</strong>
          </div>
        </div>
      )}

      {error && <ErrorState message={error} onRetry={() => void loadRuns()} />}

      <div className="panel">
        <div className="inline-form">
          <label>
            Application
            <select value={selectedApp} onChange={(e) => setSelectedApp(e.target.value)}>
              <option value="">All applications</option>
              {applications.map((app) => (
                <option key={app.application_id} value={app.application_id}>
                  {app.application_id} — {app.name}
                </option>
              ))}
            </select>
          </label>
        </div>
      </div>

      <div className="tabs">
        {STATUS_FILTERS.map((value) => (
          <button
            key={value}
            type="button"
            className={statusFilter === value ? 'tab active' : 'tab'}
            onClick={() => setStatusFilter(value)}
          >
            {value.toLowerCase()}
          </button>
        ))}
      </div>

      {loading && runs.length === 0 && <Loading />}
      {!loading && runs.length === 0 && !error && (
        <EmptyState message="No verification runs match this filter. Start one from the Backups page." />
      )}

      {runs.length > 0 && (
        <table>
          <thead>
            <tr>
              <th>Verification</th>
              <th>Backup</th>
              <th>Application</th>
              <th>Status</th>
              <th>Stage</th>
              <th>Checks</th>
              <th>Failure category</th>
              <th>Restoration</th>
              <th>Recovery time</th>
              <th>Total</th>
              <th>Queued</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr key={run.verification_id}>
                <td>
                  <code>{run.verification_id}</code>
                </td>
                <td>
                  <Link to={`/backups/${run.backup_id}`}>
                    <code>{run.backup_id}</code>
                  </Link>
                </td>
                <td>{run.application_name ?? run.application_id}</td>
                <td>
                  <RunStatusBadge status={run.status} />
                </td>
                <td>
                  <span className="hint">{run.stage}</span>
                </td>
                <td>
                  {run.checks_passed}/{run.checks_total} passed
                  {run.checks_failed > 0 && (
                    <span className="hint"> · {run.checks_failed} failed</span>
                  )}
                </td>
                <td>
                  {run.failure_category ? (
                    <span className={run.failure_category.startsWith('INFRA_') || run.failure_category === 'INTERRUPTED' ? 'text-warn' : 'text-bad'}
                          title={run.failure_summary ?? ''}>
                      {run.failure_category}
                    </span>
                  ) : '—'}
                </td>
                <td>
                  {run.database_restore_seconds == null && run.object_restore_seconds == null
                    ? '—'
                    : `${formatDuration(run.database_restore_seconds)} db · ${formatDuration(run.object_restore_seconds)} obj`}
                </td>
                <td>{formatDuration(run.recovery_time_seconds)}</td>
                <td>{formatDuration(run.duration_seconds)}</td>
                <td>{formatTimestamp(run.queued_at)}</td>
                <td>
                  <Link to={`/verifications/${run.verification_id}`}>Report</Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}
