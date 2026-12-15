import type { ColumnDef } from '@tanstack/react-table'
import { RefreshCw, ScrollText, X } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { getJob, listJobs } from '../api/controlPlane'
import type { Job, JobDetail, JobState } from '../api/types'
import { formatDuration, formatTimestamp } from '../components/format'
import { EmptyState, ErrorState, Loading } from '../components/States'
import { Button } from '../components/ui/button'
import { DataTable } from '../components/ui/data-table'
import { PageHeader, Pill, Section } from '../components/ui/layout'

const STATES: (JobState | 'ALL')[] = ['ALL', 'QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'INTERRUPTED']
const POLL_INTERVAL_MS = 3000

function stateTone(state: JobState) {
  if (state === 'SUCCEEDED') return 'ok' as const
  if (state === 'RUNNING' || state === 'QUEUED') return 'info' as const
  if (state === 'INTERRUPTED') return 'warn' as const
  return 'bad' as const
}

function jobDuration(job: Job): number | null {
  if (!job.started_at) return null
  const end = job.finished_at ? Date.parse(job.finished_at) : Date.now()
  const seconds = (end - Date.parse(job.started_at)) / 1000
  return Number.isFinite(seconds) && seconds >= 0 ? seconds : null
}

export function JobsPage() {
  const [jobs, setJobs] = useState<Job[]>([])
  const [stateFilter, setStateFilter] = useState<JobState | 'ALL'>('ALL')
  const [typeFilter, setTypeFilter] = useState('ALL')
  const [selected, setSelected] = useState<JobDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const selectedIdRef = useRef<string | null>(null)
  selectedIdRef.current = selected?.job_id ?? null

  const load = useCallback(
    async (showSpinner = true) => {
      if (showSpinner) setLoading(true)
      setError(null)
      try {
        setJobs(await listJobs(stateFilter === 'ALL' ? {} : { state: stateFilter }))
        if (selectedIdRef.current) setSelected(await getJob(selectedIdRef.current))
      } catch (err) {
        setError((err as Error).message)
      } finally {
        setLoading(false)
      }
    },
    [stateFilter],
  )

  useEffect(() => {
    void load()
  }, [load])

  // Poll only while something is actually in progress.
  const hasActive = jobs.some((job) => job.state === 'QUEUED' || job.state === 'RUNNING')
  useEffect(() => {
    if (!hasActive) return
    const timer = window.setInterval(() => void load(false), POLL_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [hasActive, load])

  const openJob = useCallback(async (jobId: string) => {
    try {
      setSelected(await getJob(jobId))
    } catch (err) {
      setError((err as Error).message)
    }
  }, [])

  const jobTypes = useMemo(() => [...new Set(jobs.map((j) => j.job_type))].sort(), [jobs])
  const rows = useMemo(
    () => (typeFilter === 'ALL' ? jobs : jobs.filter((j) => j.job_type === typeFilter)),
    [jobs, typeFilter],
  )

  const columns = useMemo<ColumnDef<Job, unknown>[]>(
    () => [
      { accessorKey: 'job_id', header: 'Job', cell: ({ row }) => <code>{row.original.job_id}</code> },
      { accessorKey: 'job_type', header: 'Type' },
      { accessorKey: 'application_id', header: 'Application' },
      {
        accessorKey: 'backup_id',
        header: 'Backup',
        cell: ({ row }) =>
          row.original.backup_id ? (
            <Link to={`/backups/${row.original.backup_id}`}><code>{row.original.backup_id}</code></Link>
          ) : '—',
      },
      {
        accessorKey: 'state',
        header: 'State',
        cell: ({ row }) => <Pill tone={stateTone(row.original.state)}>{row.original.state}</Pill>,
      },
      {
        accessorKey: 'stage',
        header: 'Stage',
        cell: ({ row }) => <span className="text-muted-foreground">{row.original.stage}</span>,
      },
      { accessorKey: 'trigger_type', header: 'Trigger' },
      {
        accessorKey: 'started_at',
        header: 'Started',
        cell: ({ row }) => formatTimestamp(row.original.started_at),
      },
      {
        id: 'duration',
        header: 'Duration',
        accessorFn: (job) => jobDuration(job) ?? -1,
        cell: ({ row }) => formatDuration(jobDuration(row.original)),
      },
      {
        accessorKey: 'error_message',
        header: 'Error',
        cell: ({ row }) =>
          row.original.error_message ? (
            <span className="line-clamp-2 max-w-[280px] text-bad" title={row.original.error_message}>
              {row.original.error_message}
            </span>
          ) : '—',
      },
      {
        id: 'logs',
        header: '',
        enableSorting: false,
        cell: ({ row }) => (
          <Button size="sm" onClick={() => void openJob(row.original.job_id)}>
            <ScrollText className="size-3.5" /> Logs
          </Button>
        ),
      },
    ],
    [openJob],
  )

  return (
    <div>
      <PageHeader
        title="Jobs and logs"
        description={`Durable backup and verification jobs with their timestamped, sanitised logs.${
          hasActive ? ' Refreshing every 3 seconds while jobs are active.' : ''
        }`}
        actions={
          <Button onClick={() => void load()} disabled={loading}>
            <RefreshCw className={loading ? 'size-3.5 animate-spin' : 'size-3.5'} /> Refresh
          </Button>
        }
      />
      {error && <ErrorState message={error} onRetry={() => void load()} />}

      {loading && jobs.length === 0 ? (
        <Loading />
      ) : (
        <DataTable
          data={rows}
          columns={columns}
          getRowId={(job) => job.job_id}
          searchPlaceholder="Search jobs, stages, errors"
          empty="No jobs match these filters. Jobs appear when a backup or verification is requested."
          rowClassName={(job) => (job.job_id === selected?.job_id ? 'row-active' : undefined)}
          toolbar={
            <>
              <select aria-label="Filter by state" value={stateFilter}
                      onChange={(e) => setStateFilter(e.target.value as JobState | 'ALL')}>
                {STATES.map((s) => <option key={s} value={s}>{s === 'ALL' ? 'All states' : s}</option>)}
              </select>
              <select aria-label="Filter by job type" value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
                <option value="ALL">All job types</option>
                {jobTypes.map((type) => <option key={type} value={type}>{type}</option>)}
              </select>
            </>
          }
        />
      )}

      {selected && (
        <Section
          title={`Job ${selected.job_id}`}
          description={`${selected.job_type} · ${selected.application_id}`}
          actions={
            <Button size="sm" variant="ghost" onClick={() => setSelected(null)} aria-label="Close job details">
              <X className="size-4" />
            </Button>
          }
        >
          <dl className="detail-list mt-0!">
            <dt>State</dt>
            <dd><Pill tone={stateTone(selected.state)}>{selected.state}</Pill></dd>
            <dt>Current stage</dt>
            <dd>{selected.stage}</dd>
            <dt>Backup</dt>
            <dd>{selected.backup_id ?? '—'}</dd>
            <dt>Started / finished</dt>
            <dd>{formatTimestamp(selected.started_at)} → {formatTimestamp(selected.finished_at)}</dd>
            <dt>Duration</dt>
            <dd>{formatDuration(jobDuration(selected))}</dd>
            {selected.error_message && (
              <>
                <dt>Error</dt>
                <dd className="error-text">{selected.error_message}</dd>
              </>
            )}
          </dl>
          <h3>Timestamped logs</h3>
          {selected.logs.length === 0 ? (
            <EmptyState message="No log entries recorded for this job." />
          ) : (
            <div className="max-h-[420px] overflow-auto rounded-md border border-border bg-input font-mono text-xs">
              {selected.logs.map((entry) => (
                <div key={entry.id} className="grid grid-cols-[170px_70px_220px_1fr] gap-3 border-b border-border px-3 py-1.5 last:border-b-0">
                  <span className="text-muted-foreground">{formatTimestamp(entry.created_at)}</span>
                  <span className={entry.severity === 'ERROR' ? 'text-bad' : entry.severity === 'WARNING' ? 'text-warn' : 'text-muted-foreground'}>
                    {entry.severity}
                  </span>
                  <span className="truncate text-muted-foreground" title={entry.stage}>{entry.stage}</span>
                  <span className="break-words">{entry.message}</span>
                </div>
              ))}
            </div>
          )}
        </Section>
      )}
    </div>
  )
}
