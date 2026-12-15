import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  datasetDownloadUrl,
  getDatasetQuality,
  getResearchStatus,
  listDatasets,
  listResearchRuns,
  listResearchScenarios,
} from '../api/controlPlane'
import type {
  DatasetQuality,
  DatasetVersion,
  ResearchRun,
  ResearchScenario,
  ResearchStatus,
} from '../api/types'
import { formatBytes, formatDuration, formatTimestamp } from '../components/format'
import { EmptyState, ErrorState, Loading } from '../components/States'

const POLL_INTERVAL_MS = 4000
const ACTIVE_RUN_STATUSES = new Set(['PENDING', 'RUNNING'])

function runStatusClass(status: string): string {
  if (status === 'COMPLETED') return 'badge badge-success'
  if (status === 'RUNNING' || status === 'PENDING') return 'badge badge-info'
  if (status === 'FAILED') return 'badge badge-danger'
  return 'badge badge-warning'
}

function qualityClass(status: string): string {
  if (status === 'OK') return 'badge badge-success'
  if (status === 'WARNING') return 'badge badge-warning'
  if (status === 'UNUSABLE') return 'badge badge-danger'
  return 'badge badge-muted'
}

/** Outcome cell. A mismatch against the expectation is shown, never hidden. */
function OutcomeCell({ scenario }: { scenario: ResearchScenario }) {
  if (!scenario.actual_outcome) {
    return <span className="muted">—</span>
  }
  const matched = scenario.outcome_matched_expectation
  return (
    <span className={matched === false ? 'outcome-mismatch' : undefined}>
      {scenario.actual_outcome}
      {matched === false && ' (unexpected)'}
    </span>
  )
}

export function ResearchPage() {
  const [status, setStatus] = useState<ResearchStatus | null>(null)
  const [runs, setRuns] = useState<ResearchRun[]>([])
  const [datasets, setDatasets] = useState<DatasetVersion[]>([])
  const [selectedRun, setSelectedRun] = useState<string>('')
  const [scenarios, setScenarios] = useState<ResearchScenario[]>([])
  const [selectedDataset, setSelectedDataset] = useState<string>('')
  const [quality, setQuality] = useState<DatasetQuality | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async (showSpinner = true) => {
    if (showSpinner) setLoading(true)
    setError(null)
    try {
      const [statusPayload, runList, datasetList] = await Promise.all([
        getResearchStatus(),
        listResearchRuns(),
        listDatasets(),
      ])
      setStatus(statusPayload)
      setRuns(runList)
      setDatasets(datasetList)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  // Poll only while a run is actually in flight.
  useEffect(() => {
    if (!runs.some((run) => ACTIVE_RUN_STATUSES.has(run.status))) return
    const timer = window.setInterval(() => void load(false), POLL_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [runs, load])

  useEffect(() => {
    if (!selectedRun) {
      setScenarios([])
      return
    }
    listResearchScenarios(selectedRun)
      .then(setScenarios)
      .catch((err: Error) => setError(err.message))
  }, [selectedRun, runs])

  useEffect(() => {
    if (!selectedDataset) {
      setQuality(null)
      return
    }
    getDatasetQuality(selectedDataset)
      .then(setQuality)
      .catch((err: Error) => setError(err.message))
  }, [selectedDataset])

  if (loading) return <Loading label="Loading research runs…" />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />

  return (
    <section>
      <header className="page-header">
        <div>
          <h1>Research</h1>
          <p className="page-subtitle">
            Dataset generation for restore-failure prediction. Every row comes from a
            backup that was really captured and really restored; nothing here is
            simulated.
          </p>
        </div>
      </header>

      {status && !status.generation_available && (
        <div className="environment-note">
          <strong>Dataset generation is not available.</strong> {status.reason} Runs and
          datasets already generated, if any, are still shown below.
        </div>
      )}

      {status && (
        <p className="muted">
          Feature schema version <code>{status.feature_schema_version}</code>. Limits per
          run: {status.max_scenarios_per_run} scenarios, {status.max_storage_mb} MB,{' '}
          {status.max_duration_minutes} minutes.
        </p>
      )}

      <h2>Research runs</h2>
      {runs.length === 0 ? (
        <EmptyState
          message={
            'No research run has been generated yet. Dataset generation requires the ' +
            'running research infrastructure and is started from the research CLI: ' +
            'docker compose --profile research run --rm research-runner ' +
            'python -m research.cli generate --config research/configs/smoke.json'
          }
        />
      ) : (
        <table className="data-table">
          <thead>
            <tr>
              <th>Run</th>
              <th>Configuration</th>
              <th>Status</th>
              <th>Progress</th>
              <th>Planned</th>
              <th>Completed</th>
              <th>Excluded</th>
              <th>Errors</th>
              <th>Generated</th>
              <th>Started</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr key={run.research_run_id}>
                <td>
                  <code>{run.research_run_id}</code>
                </td>
                <td>
                  {run.config_name}
                  <span className="muted"> seed {run.seed}</span>
                </td>
                <td>
                  <span className={runStatusClass(run.status)}>{run.status}</span>
                </td>
                <td>
                  {run.progress_ratio == null
                    ? '—'
                    : `${Math.round(run.progress_ratio * 100)}%`}
                </td>
                <td>{run.total_scenarios}</td>
                <td>{run.completed_scenarios}</td>
                <td>{run.excluded_scenarios}</td>
                <td>{run.error_count}</td>
                <td>{formatBytes(run.generated_bytes)}</td>
                <td>{formatTimestamp(run.started_at)}</td>
                <td className="row-actions">
                  <button
                    type="button"
                    onClick={() =>
                      setSelectedRun(
                        selectedRun === run.research_run_id ? '' : run.research_run_id,
                      )
                    }
                  >
                    {selectedRun === run.research_run_id ? 'Hide scenarios' : 'Scenarios'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {selectedRun && (
        <>
          <h2>Scenario results for {selectedRun}</h2>
          {scenarios.length === 0 ? (
            <EmptyState message="This run has no scenarios recorded." />
          ) : (
            <table className="data-table check-table">
              <thead>
                <tr>
                  <th>Scenario</th>
                  <th>Group</th>
                  <th>Profile</th>
                  <th>Type</th>
                  <th>Backup</th>
                  <th>Verification</th>
                  <th>Expected</th>
                  <th>Actual</th>
                  <th>Status</th>
                  <th>In dataset</th>
                </tr>
              </thead>
              <tbody>
                {scenarios.map((scenario) => (
                  <tr key={scenario.scenario_id}>
                    <td>
                      <code>{scenario.scenario_id}</code>
                    </td>
                    <td className="muted">{scenario.workload_group_id}</td>
                    <td>{scenario.workload_profile}</td>
                    <td>{scenario.scenario_type}</td>
                    <td>
                      {scenario.backup_id ? (
                        <Link to={`/backups/${scenario.backup_id}`}>
                          {scenario.backup_id}
                        </Link>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                    <td>
                      {scenario.verification_id ? (
                        <Link to={`/verifications/${scenario.verification_id}`}>
                          {scenario.verification_id}
                        </Link>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                    <td>{scenario.expected_outcome}</td>
                    <td>
                      <OutcomeCell scenario={scenario} />
                    </td>
                    <td>{scenario.status}</td>
                    <td>
                      {scenario.included_in_dataset
                        ? 'Yes'
                        : scenario.exclusion_reason || 'Not yet'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}

      <h2>Dataset inventory</h2>
      {datasets.length === 0 ? (
        <EmptyState
          message={
            'No dataset has been exported yet. Export one after a research run with: ' +
            'python -m research.cli export --run-id <run> --dataset-version v1'
          }
        />
      ) : (
        <table className="data-table">
          <thead>
            <tr>
              <th>Version</th>
              <th>Samples</th>
              <th>Healthy</th>
              <th>Failed</th>
              <th>Excluded</th>
              <th>Features</th>
              <th>Groups</th>
              <th>Generated</th>
              <th>Quality</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {datasets.map((dataset) => (
              <tr key={dataset.dataset_id}>
                <td>
                  <code>{dataset.dataset_version}</code>
                </td>
                <td>{dataset.row_count}</td>
                <td>{dataset.healthy_count}</td>
                <td>{dataset.failed_count}</td>
                <td>{dataset.excluded_row_count}</td>
                <td>{dataset.feature_count}</td>
                <td>{dataset.group_count}</td>
                <td>{formatTimestamp(dataset.created_at)}</td>
                <td>
                  <span className={qualityClass(dataset.quality_status)}>
                    {dataset.quality_status}
                  </span>
                </td>
                <td className="row-actions">
                  <button
                    type="button"
                    onClick={() =>
                      setSelectedDataset(
                        selectedDataset === dataset.dataset_id ? '' : dataset.dataset_id,
                      )
                    }
                  >
                    {selectedDataset === dataset.dataset_id ? 'Hide quality' : 'Quality'}
                  </button>
                  {dataset.available_files.map((filename) => (
                    <a
                      key={filename}
                      className="download-link"
                      href={datasetDownloadUrl(dataset.dataset_id, filename)}
                    >
                      {filename}
                    </a>
                  ))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {quality && <QualitySection quality={quality} />}
    </section>
  )
}

function QualitySection({ quality }: { quality: DatasetQuality }) {
  const report = quality.report
  const classes = report.class_distribution || {}
  const splits = report.splits?.counts || {}
  const missing = Object.entries(report.missing_values || {}).filter(
    ([, value]) => value.missing > 0,
  )
  const warnings = report.warnings || []

  return (
    <>
      <h2>Dataset quality: {quality.dataset_version}</h2>
      <div className="outcome-grid">
        <div className="outcome-card">
          <h3>Class distribution</h3>
          <p>Verified recoverable (0): {classes.healthy_label_0 ?? 0}</p>
          <p>Confirmed failure (1): {classes.failed_label_1 ?? 0}</p>
        </div>
        <div className="outcome-card">
          <h3>Splits</h3>
          <p>Train: {splits.train ?? 0}</p>
          <p>Validation: {splits.validation ?? 0}</p>
          <p>Test: {splits.test ?? 0}</p>
          <p>Holdout: {splits.holdout ?? 0}</p>
        </div>
        <div className="outcome-card">
          <h3>Leakage check</h3>
          <p>{report.leakage?.passed === false ? 'Failed' : 'Passed'}</p>
          <p className="muted">
            Grouped by workload lineage; no group spans two splits.
          </p>
        </div>
        <div className="outcome-card">
          <h3>Generation</h3>
          <p>
            Duration:{' '}
            {formatDuration(
              (report.totals?.generation_duration_seconds as number | null) ?? null,
            )}
          </p>
          <p>
            Independent groups:{' '}
            {report.totals?.independent_workload_groups ?? '—'}
          </p>
        </div>
      </div>

      <h3>Failure categories</h3>
      <ul className="plain-list">
        {Object.entries(report.failure_category_distribution || {}).map(
          ([name, count]) => (
            <li key={name}>
              {name}: {count}
            </li>
          ),
        )}
      </ul>

      <h3>Missing values</h3>
      {missing.length === 0 ? (
        <p className="muted">No feature has a missing value in this dataset.</p>
      ) : (
        <ul className="plain-list">
          {missing.map(([name, value]) => (
            <li key={name}>
              {name}: {value.missing} ({Math.round(value.share * 100)}%)
              {value.nullable_by_design && ' — null is a documented state for this feature'}
            </li>
          ))}
        </ul>
      )}

      <h3>Data quality warnings</h3>
      {warnings.length === 0 ? (
        <p className="muted">No warnings were recorded for this dataset.</p>
      ) : (
        <ul className="plain-list warning-list">
          {warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      )}
      <p className="muted">
        Warnings describe real weaknesses in the generated data. They are reported
        rather than corrected: resampling or imputing here would hide them from the
        experiments that depend on this dataset.
      </p>
    </>
  )
}
