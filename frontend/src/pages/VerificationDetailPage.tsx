import { Loader2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { getVerificationReport } from '../api/controlPlane'
import type { VerificationCheck, VerificationReport } from '../api/types'
import { formatBytes, formatDuration, formatTimestamp } from '../components/format'
import { ErrorState, Loading } from '../components/States'
import { Pill } from '../components/ui/layout'
import {
  CheckStatusBadge,
  RunStatusBadge,
  VerdictNote,
} from '../components/VerificationBadge'

const POLL_INTERVAL_MS = 3000

const LEVELS = [
  { number: 1, name: 'Backup and file integrity' },
  { number: 2, name: 'File format validation' },
  { number: 3, name: 'Database validation' },
  { number: 4, name: 'Cross-service application consistency' },
  { number: 5, name: 'Restored application functionality' },
]

type LevelState = 'PASSED' | 'FAILED' | 'ERROR' | 'SKIPPED' | 'NOT REACHED'
const LEVEL_PILL: Record<LevelState, 'ok' | 'bad' | 'warn' | 'muted'> = {
  PASSED: 'ok',
  FAILED: 'bad',
  ERROR: 'warn',
  SKIPPED: 'muted',
  'NOT REACHED': 'muted',
}
const LEVEL_TONE: Record<LevelState, string> = {
  PASSED: 'border-t-2 border-t-ok',
  FAILED: 'border-t-2 border-t-bad',
  ERROR: 'border-t-2 border-t-warn',
  SKIPPED: 'border-t-2 border-t-border-strong',
  'NOT REACHED': 'border-t-2 border-t-border-strong opacity-80',
}

function summariseLevel(checks: VerificationCheck[], level: number) {
  const at = checks.filter((check) => check.level === level)
  const count = (status: string) => at.filter((check) => check.status === status).length
  const passed = count('PASSED')
  const failed = count('FAILED')
  const errored = count('ERROR')
  const skipped = count('SKIPPED')
  let state: LevelState = 'NOT REACHED'
  if (failed) state = 'FAILED'
  else if (errored) state = 'ERROR'
  else if (passed) state = 'PASSED'
  else if (skipped) state = 'SKIPPED'
  return { total: at.length, passed, failed, errored, skipped, state }
}

function outcome(value: boolean | null): string {
  // null is not "no". It means the run never got far enough to find out.
  if (value === null) return 'Not reached'
  return value ? 'Yes' : 'No'
}

export function VerificationDetailPage() {
  const { verificationId = '' } = useParams()
  const [report, setReport] = useState<VerificationReport | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(
    async (showSpinner = true) => {
      if (showSpinner) setLoading(true)
      setError(null)
      try {
        setReport(await getVerificationReport(verificationId))
      } catch (err) {
        setError((err as Error).message)
      } finally {
        setLoading(false)
      }
    },
    [verificationId],
  )

  useEffect(() => {
    void load()
  }, [load])

  const active = report?.run.status === 'QUEUED' || report?.run.status === 'RUNNING'
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => void load(false), POLL_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [active, load])

  if (loading && !report) return <Loading />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />
  if (!report) return <ErrorState message="Verification not found." />

  const { run } = report

  return (
    <section>
      <div className="page-header">
        <div>
          <h1>Verification {run.verification_id}</h1>
          <p className="page-sub">
            Backup <Link to={`/backups/${run.backup_id}`}>{run.backup_id}</Link>
            {report.application_name ? ` · ${report.application_name}` : ''} ·{' '}
            {run.trigger_type.toLowerCase()} trigger
          </p>
        </div>
        <div>
          <RunStatusBadge status={run.status} />
          <button type="button" onClick={() => void load()} disabled={loading}>
            {loading ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </div>

      <VerdictNote
        status={run.status}
        infrastructureFailure={report.infrastructure_failure}
      />
      <p>{report.verdict_explanation}</p>

      {/* Three separate questions, reported separately on purpose: a backup
          can be readable and restorable while the application still does not
          work on the restored data. */}
      <div className="outcome-grid">
        <div className="outcome-card">
          <h4>Backup readable</h4>
          <strong>{outcome(run.backup_readable)}</strong>
        </div>
        <div className="outcome-card">
          <h4>Restoration succeeded</h4>
          <strong>{outcome(run.restore_succeeded)}</strong>
        </div>
        <div className="outcome-card">
          <h4>Application recovered</h4>
          <strong>{outcome(run.application_recovered)}</strong>
        </div>
      </div>

      <div className="summary-row">
        <div>
          <span className="summary-label">Checks passed</span>
          <strong>
            {run.checks_passed}/{run.checks_total}
          </strong>
        </div>
        <div>
          <span className="summary-label">Rows restored</span>
          <strong>{run.rows_restored ?? '—'}</strong>
        </div>
        <div>
          <span className="summary-label">Files restored</span>
          <strong>{run.objects_restored ?? '—'}</strong>
        </div>
        <div>
          <span className="summary-label">Data restored</span>
          <strong>{formatBytes(run.bytes_restored)}</strong>
        </div>
        <div>
          {/* Measured, not the RTO target configured in the backup policy. */}
          <span className="summary-label">Measured recovery time</span>
          <strong>{formatDuration(run.recovery_time_seconds)}</strong>
        </div>
      </div>

      {active && (
        <p className="state flex items-center gap-2">
          <Loader2 className="size-4 animate-spin" aria-hidden /> Current stage:{' '}
          <strong>{run.stage}</strong>
        </p>
      )}

      <h2>Validation levels</h2>
      <ol className="m-0 grid list-none gap-0 p-0 md:grid-cols-5" aria-label="Five validation levels">
        {LEVELS.map((level) => {
          const summary = summariseLevel(report.checks, level.number)
          return (
            <li
              key={level.number}
              className={`border border-border bg-surface p-3 md:border-l-0 md:first:border-l ${LEVEL_TONE[summary.state]}`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs uppercase tracking-wide text-muted-foreground">Level {level.number}</span>
                <Pill tone={LEVEL_PILL[summary.state]}>{summary.state}</Pill>
              </div>
              <div className="mt-1 text-sm font-medium">{level.name}</div>
              <div className="mt-1 text-xs text-muted-foreground">
                {summary.total === 0
                  ? 'No checks recorded at this level.'
                  : `${summary.passed} passed · ${summary.failed} failed · ${summary.errored} error · ${summary.skipped} skipped`}
              </div>
            </li>
          )
        })}
      </ol>
      <p className="hint">
        A level counts as passed only when it has at least one passing check and no failed or
        errored check. Skipped checks are reported as skipped, never as passed.
      </p>

      {report.failed_checks.length > 0 && (
        <>
          <h2>What went wrong</h2>
          <table className="check-table">
            <thead>
              <tr>
                <th>Check</th>
                <th>Expected</th>
                <th>Actual</th>
                <th>Detail</th>
              </tr>
            </thead>
            <tbody>
              {report.failed_checks.map((check) => (
                <tr key={check.sequence}>
                  <td>
                    {check.name}
                    <div className="hint">
                      Level {check.level} · <CheckStatusBadge status={check.status} />
                    </div>
                  </td>
                  <td className="check-evidence">{check.expected ?? '—'}</td>
                  <td className="check-evidence">{check.actual ?? '—'}</td>
                  <td className="check-evidence">{check.detail ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      <h2>All checks</h2>
      {report.checks.length === 0 ? (
        <p className="hint">
          No checks were recorded. The run did not get far enough to gather evidence.
        </p>
      ) : (
        <table className="check-table">
          <thead>
            <tr>
              <th>#</th>
              <th>Level</th>
              <th>Check</th>
              <th>Status</th>
              <th>Expected</th>
              <th>Actual</th>
              <th>Items</th>
              <th>Duration</th>
            </tr>
          </thead>
          <tbody>
            {report.checks.map((check) => (
              <tr key={check.sequence}>
                <td>{check.sequence + 1}</td>
                <td>{check.level}</td>
                <td>
                  {check.name}
                  {check.detail && <div className="hint">{check.detail}</div>}
                </td>
                <td>
                  <CheckStatusBadge status={check.status} />
                </td>
                <td className="check-evidence">{check.expected ?? '—'}</td>
                <td className="check-evidence">{check.actual ?? '—'}</td>
                <td>
                  {check.items_checked == null
                    ? '—'
                    : `${check.items_checked - (check.items_failed ?? 0)}/${check.items_checked}`}
                </td>
                <td>{formatDuration(check.duration_seconds)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h2>Run details</h2>
      <dl className="detail-list">
        <dt>Queued</dt>
        <dd>{formatTimestamp(run.queued_at)}</dd>
        <dt>Started</dt>
        <dd>{formatTimestamp(run.started_at)}</dd>
        <dt>Completed</dt>
        <dd>{formatTimestamp(run.completed_at)}</dd>
        <dt>Total duration</dt>
        <dd>{formatDuration(run.duration_seconds)}</dd>
        <dt>Database restore</dt>
        <dd>{formatDuration(run.database_restore_seconds)}</dd>
        <dt>Object restore</dt>
        <dd>{formatDuration(run.object_restore_seconds)}</dd>
        <dt>Validation</dt>
        <dd>{formatDuration(run.validation_seconds)}</dd>
        <dt>Failure category</dt>
        <dd>{run.failure_category ?? '—'}</dd>
        <dt>Failure summary</dt>
        <dd>{run.failure_summary ?? '—'}</dd>
        <dt>Recovery environment cleanup</dt>
        <dd>
          {run.cleanup_status}
          {run.cleanup_error && (
            <div className="hint">
              {run.cleanup_error} — recorded separately; it does not change the verdict.
            </div>
          )}
        </dd>
        <dt>Backup created</dt>
        <dd>{formatTimestamp(report.backup_created_at)}</dd>
      </dl>
    </section>
  )
}
