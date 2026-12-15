import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  getBackupStatistics,
  getMLStatus,
  getSchedulingStatus,
  getSystemStatus,
  getVerificationStatistics,
  listBackups,
  listJobs,
  listVerificationPlans,
  listVerifications,
} from '../api/controlPlane'
import type {
  BackupListItem,
  BackupStatistics,
  Job,
  MLStatus,
  SchedulingStatus,
  SystemStatus,
  VerificationPlan,
  VerificationRunListItem,
  VerificationStatistics,
} from '../api/types'
import { CategoryBars, ChartFrame, StackedDaily } from '../components/charts'
import { formatBytes, formatDuration, formatTimestamp } from '../components/format'
import { PlanStatusBadge, StrategyLabel } from '../components/PlanBadges'
import { ErrorState, EmptyState, Loading } from '../components/States'
import { StatusBadge } from '../components/StatusBadge'
import { Button } from '../components/ui/button'
import { PageHeader, Pill, Section, StatStrip } from '../components/ui/layout'
import { ReadinessBadge, RunStatusBadge } from '../components/VerificationBadge'

const SERVICE_LABELS: Record<string, string> = {
  backend: 'Control plane API',
  control_database: 'Control plane database (SQLite)',
  postgresql: 'Demo PostgreSQL',
  object_storage: 'SeaweedFS object storage',
  demo_application: 'Demo invoice application',
}

interface OverviewData {
  status?: SystemStatus
  backupStats?: BackupStatistics
  verificationStats?: VerificationStatistics
  backups?: BackupListItem[]
  runs?: VerificationRunListItem[]
  jobs?: Job[]
  ml?: MLStatus
  scheduling?: SchedulingStatus
  plans?: VerificationPlan[]
  errors: string[]
}

/** Backups per day from the real records returned by the API. */
function dailyBackupSeries(backups: BackupListItem[]) {
  const days = new Map<string, { day: string; completed: number; failed: number; active: number }>()
  for (const backup of backups) {
    const day = backup.created_at.slice(0, 10)
    const entry = days.get(day) ?? { day, completed: 0, failed: 0, active: 0 }
    if (backup.status === 'COMPLETED') entry.completed += 1
    else if (backup.status === 'FAILED') entry.failed += 1
    else entry.active += 1
    days.set(day, entry)
  }
  return [...days.values()].sort((a, b) => a.day.localeCompare(b.day)).slice(-14)
}

export function OverviewPage() {
  const [data, setData] = useState<OverviewData>({ errors: [] })
  const [loading, setLoading] = useState(true)

  const load = useCallback(async () => {
    setLoading(true)
    const sources = [
      ['status', getSystemStatus()],
      ['backupStats', getBackupStatistics()],
      ['verificationStats', getVerificationStatistics()],
      ['backups', listBackups()],
      ['runs', listVerifications()],
      ['jobs', listJobs()],
      ['ml', getMLStatus()],
      ['scheduling', getSchedulingStatus()],
      ['plans', listVerificationPlans()],
    ] as const
    // Each source renders as soon as it arrives, so one slow probe (for
    // example an unreachable database host) never holds up the rest.
    setData({ errors: [] })
    await Promise.allSettled(
      sources.map(([key, promise]) =>
        promise.then(
          (value) => setData((current) => ({ ...current, [key]: value })),
          (reason: Error) =>
            setData((current) => ({ ...current, errors: [...current.errors, `${key}: ${reason.message}`] })),
        ),
      ),
    )
    setLoading(false)
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const { status, backupStats, verificationStats, backups, runs, jobs, ml, scheduling, plans } = data
  const series = useMemo(() => dailyBackupSeries(backups ?? []), [backups])
  const activeJobs = (jobs ?? []).filter((j) => j.state === 'RUNNING' || j.state === 'QUEUED')
  const latestPlan = plans?.[0]
  const readiness = verificationStats?.backups_by_readiness ?? {}

  const unreachable = !loading && data.errors.length > 0 && !status && !backupStats

  return (
    <div>
      <PageHeader
        title="Operations overview"
        description="Live state reported by the control plane. Every figure on this page comes from the API; nothing is estimated or sampled."
        actions={
          <Button onClick={() => void load()} disabled={loading}>
            <RefreshCw className={loading ? 'size-3.5 animate-spin' : 'size-3.5'} /> Refresh
          </Button>
        }
      />

      {loading && !status && <Loading label="Probing infrastructure; other sections load independently…" />}
      {unreachable ? (
        <ErrorState message={`The control plane did not respond. ${data.errors[0]}`} onRetry={() => void load()} />
      ) : (
        data.errors.map((message) => <ErrorState key={message} message={`Partially unavailable: ${message}`} />)
      )}

      <StatStrip
        items={[
          {
            label: 'Infrastructure',
            value: status ? <StatusBadge status={status.overall_status} /> : '—',
            hint: status ? `checked ${formatTimestamp(status.checked_at)}` : undefined,
          },
          { label: 'Applications', value: status?.registered_applications ?? '—' },
          {
            label: 'Backups',
            value: backupStats?.total_backups ?? '—',
            hint: backupStats ? `${formatBytes(backupStats.total_backup_size_bytes)} stored` : undefined,
          },
          {
            label: 'Backup outcomes',
            value: backupStats ? (
              <span>
                <span className="text-ok">{backupStats.completed_backups}</span>
                <span className="text-muted-foreground"> / </span>
                <span className="text-bad">{backupStats.failed_backups}</span>
              </span>
            ) : '—',
            hint: 'completed / failed',
          },
          {
            label: 'Running jobs',
            value: backupStats?.active_jobs ?? activeJobs.length,
            tone: activeJobs.length ? 'info' : undefined,
          },
          {
            label: 'Operational model',
            value: ml ? (ml.prediction_available ? <Pill tone="ok">active</Pill> : <Pill tone="warn">unavailable</Pill>) : '—',
            hint: ml?.active_model ? `${ml.active_model.model_name} ${ml.active_model.model_version}` : 'no research model active',
          },
        ]}
      />

      <div className="mb-4 grid gap-4 lg:grid-cols-2">
        {verificationStats && verificationStats.backups_total > 0 ? (
          <ChartFrame
            title="Recovery readiness"
            caption="Latest verification state of every backup. Inconclusive means the lab failed, not the backup."
          >
            <CategoryBars
              data={[
                { name: 'Verified', value: readiness.VERIFIED ?? 0, tone: 'ok' },
                { name: 'Failed', value: readiness.VERIFICATION_FAILED ?? 0, tone: 'bad' },
                { name: 'Inconclusive', value: readiness.INCONCLUSIVE ?? 0, tone: 'warn' },
                { name: 'Verifying', value: readiness.VERIFYING ?? 0, tone: 'info' },
                { name: 'Untested', value: readiness.UNTESTED ?? 0, tone: 'muted' },
              ]}
            />
          </ChartFrame>
        ) : (
          <Section title="Recovery readiness">
            <EmptyState
              message={verificationStats ? 'No backups exist yet, so there is no readiness to show.' : 'Verification statistics are unavailable.'}
            />
          </Section>
        )}
        {series.length > 0 ? (
          <ChartFrame
            title="Backups created per day"
            caption={`From the ${backups?.length ?? 0} backup records returned by the API (last 14 active days).`}
          >
            <StackedDaily
              data={series}
              series={[
                { key: 'completed', label: 'Completed', tone: 'ok' },
                { key: 'failed', label: 'Failed', tone: 'bad' },
                { key: 'active', label: 'Queued / running', tone: 'info' },
              ]}
            />
          </ChartFrame>
        ) : (
          <Section title="Backups created per day">
            <EmptyState message="No backups yet. Create one from the Backups page." />
          </Section>
        )}
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <Section
          title="Recent backups"
          actions={<Link to="/backups" className="text-xs">All backups</Link>}
          flush
        >
          {backups && backups.length > 0 ? (
            <table className="mb-0! border-0!">
              <thead>
                <tr><th>Backup</th><th>Application</th><th>Status</th><th>Verification</th><th>Size</th><th>Created</th></tr>
              </thead>
              <tbody>
                {backups.slice(0, 6).map((b) => (
                  <tr key={b.backup_id}>
                    <td><Link to={`/backups/${b.backup_id}`}><code>{b.backup_id}</code></Link></td>
                    <td>{b.application_name ?? b.application_id}</td>
                    <td><Pill tone={b.status === 'COMPLETED' ? 'ok' : b.status === 'FAILED' ? 'bad' : 'info'}>{b.status}</Pill></td>
                    <td><ReadinessBadge status={b.verification_status} /></td>
                    <td>{formatBytes(b.total_size_bytes)}</td>
                    <td>{formatTimestamp(b.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <div className="p-4"><EmptyState message="No backups recorded." /></div>
          )}
        </Section>

        <Section
          title="Recent verifications"
          actions={<Link to="/verifications" className="text-xs">All runs</Link>}
          flush
        >
          {runs && runs.length > 0 ? (
            <table className="mb-0! border-0!">
              <thead>
                <tr><th>Run</th><th>Backup</th><th>Status</th><th>Stage</th><th>Recovery time</th></tr>
              </thead>
              <tbody>
                {runs.slice(0, 6).map((r) => (
                  <tr key={r.verification_id}>
                    <td><Link to={`/verifications/${r.verification_id}`}><code>{r.verification_id}</code></Link></td>
                    <td><code>{r.backup_id}</code></td>
                    <td><RunStatusBadge status={r.status} /></td>
                    <td className="text-muted-foreground">{r.stage}</td>
                    <td>{formatDuration(r.recovery_time_seconds)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <div className="p-4"><EmptyState message="No verification has run yet." /></div>
          )}
        </Section>

        <Section title="Running jobs" actions={<Link to="/jobs" className="text-xs">Jobs and logs</Link>} flush>
          {activeJobs.length > 0 ? (
            <table className="mb-0! border-0!">
              <thead><tr><th>Job</th><th>Type</th><th>State</th><th>Stage</th><th>Started</th></tr></thead>
              <tbody>
                {activeJobs.map((job) => (
                  <tr key={job.job_id}>
                    <td><code>{job.job_id}</code></td>
                    <td>{job.job_type}</td>
                    <td><Pill tone="info">{job.state}</Pill></td>
                    <td className="text-muted-foreground">{job.stage}</td>
                    <td>{formatTimestamp(job.started_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <div className="p-4"><EmptyState message="No job is queued or running." /></div>
          )}
        </Section>

        <Section
          title="Verification scheduling"
          actions={<Link to="/scheduling" className="text-xs">Scheduler</Link>}
        >
          {scheduling ? (
            <dl className="detail-list my-0!">
              <dt>Scheduler thread</dt>
              <dd>{scheduling.verification_scheduler_enabled ? 'enabled' : 'disabled'}</dd>
              <dt>Automatic execution</dt>
              <dd>{scheduling.automatic_execution_allowed ? 'allowed' : 'disabled (plans wait for approval)'}</dd>
              <dt>Policies</dt>
              <dd>{scheduling.policy_count} ({scheduling.enabled_policy_count} enabled)</dd>
              <dt>Eligible backups</dt>
              <dd>{scheduling.default_eligible_candidate_count} (development defaults)</dd>
              <dt>Latest plan</dt>
              <dd>
                {latestPlan ? (
                  <span className="flex flex-wrap items-center gap-2">
                    <Link to={`/scheduling/plans/${latestPlan.plan_id}`}><code>{latestPlan.plan_id}</code></Link>
                    <PlanStatusBadge status={latestPlan.status} />
                    <span className="text-muted-foreground"><StrategyLabel plan={latestPlan} /></span>
                  </span>
                ) : 'none generated'}
              </dd>
              {latestPlan && (
                <>
                  <dt>Verification budget</dt>
                  <dd>
                    {formatDuration(latestPlan.estimated_used_seconds)} estimated of{' '}
                    {formatDuration(latestPlan.budget_seconds)}; {formatDuration(latestPlan.actual_consumed_seconds)} consumed
                    {latestPlan.budget_overrun_seconds > 0 && (
                      <Pill tone="bad"> overrun {formatDuration(latestPlan.budget_overrun_seconds)}</Pill>
                    )}
                  </dd>
                </>
              )}
            </dl>
          ) : (
            <EmptyState message="Scheduling status is unavailable." />
          )}
        </Section>
      </div>

      {status && (
        <Section title="Service health" description="Real probes made by the control plane." flush>
          <table className="mb-0! border-0!">
            <thead><tr><th>Service</th><th>Status</th><th>Latency</th><th>Detail</th></tr></thead>
            <tbody>
              {Object.entries(status.details).map(([key, detail]) => (
                <tr key={key}>
                  <td>{SERVICE_LABELS[key] ?? key}</td>
                  <td><StatusBadge status={detail.status} /></td>
                  <td>{detail.latency_ms != null ? `${detail.latency_ms} ms` : '—'}</td>
                  <td className="detail-cell">{detail.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {verificationStats && (
        <p className="hint">
          {verificationStats.untested_count} backup(s) have never been restore-tested. Verified share is measured
          against every backup:{' '}
          {verificationStats.verified_share === null
            ? 'no backups yet'
            : `${(verificationStats.verified_share * 100).toFixed(0)}%`}
          . Mean measured recovery time: {formatDuration(verificationStats.average_recovery_time_seconds)}.
        </p>
      )}
    </div>
  )
}
