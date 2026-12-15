import { CheckCircle2, Circle, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  compareModels,
  getModelMetrics,
  getResearchStatus,
  listDatasets,
  listSchedulingEvaluations,
} from '../api/controlPlane'
import type {
  DatasetVersion,
  ModelComparison,
  ModelMetrics,
  ResearchStatus,
  SchedulingEvaluations,
} from '../api/types'
import { ChartFrame, MultiLine } from '../components/charts'
import { formatTimestamp } from '../components/format'
import { MetricsPanel } from '../components/MetricsPanel'
import { EmptyState, ErrorState, Loading } from '../components/States'
import { Button } from '../components/ui/button'
import { PageHeader, Pill, Section } from '../components/ui/layout'

function value(v: number | null | undefined): string {
  return v === null || v === undefined ? '—' : v.toFixed(3)
}

/** Pivot evaluation summary rows into one line per strategy over budget levels. */
function pivot(
  rows: SchedulingEvaluations['evaluations'][number]['summary'],
  metric: 'recall' | 'dispatch_recall' | 'failures_per_hour' | 'precision',
) {
  const strategies = [...new Set(rows.map((r) => r.strategy_label ?? r.strategy))]
  const budgets = [...new Set(rows.map((r) => r.budget_fraction))].sort((a, b) => a - b)
  const data = budgets.map((budget) => {
    const point: Record<string, number | string | null> = { budget: `${Math.round(budget * 100)}%` }
    for (const row of rows.filter((r) => r.budget_fraction === budget)) {
      point[row.strategy_label ?? row.strategy] = (row[metric] as number | null | undefined) ?? null
    }
    return point
  })
  return { data, strategies }
}

export function ResearchEvaluationPage() {
  const [research, setResearch] = useState<ResearchStatus | null>(null)
  const [datasets, setDatasets] = useState<DatasetVersion[]>([])
  const [models, setModels] = useState<ModelComparison | null>(null)
  const [evaluations, setEvaluations] = useState<SchedulingEvaluations | null>(null)
  const [modelId, setModelId] = useState('')
  const [metrics, setMetrics] = useState<ModelMetrics | null>(null)
  const [evaluationId, setEvaluationId] = useState('')
  const [loading, setLoading] = useState(true)
  const [errors, setErrors] = useState<string[]>([])

  const load = useCallback(async () => {
    setLoading(true)
    const results = await Promise.allSettled([
      getResearchStatus(),
      listDatasets(),
      compareModels(),
      listSchedulingEvaluations(),
    ])
    const failures: string[] = []
    const [r, d, m, e] = results
    if (r.status === 'fulfilled') setResearch(r.value)
    else failures.push(`research status: ${(r.reason as Error).message}`)
    if (d.status === 'fulfilled') setDatasets(d.value)
    else failures.push(`datasets: ${(d.reason as Error).message}`)
    if (m.status === 'fulfilled') setModels(m.value)
    else failures.push(`models: ${(m.reason as Error).message}`)
    if (e.status === 'fulfilled') {
      setEvaluations(e.value)
      setEvaluationId((current) => current || e.value.evaluations[0]?.evaluation_id || '')
    } else failures.push(`evaluations: ${(e.reason as Error).message}`)
    setErrors(failures)
    setLoading(false)
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (!modelId) {
      setMetrics(null)
      return
    }
    void getModelMetrics(modelId).then(setMetrics).catch(() => setMetrics(null))
  }, [modelId])

  const researchModels = useMemo(() => (models?.models ?? []).filter((m) => m.origin === 'RESEARCH'), [models])
  const fixtureModels = useMemo(() => (models?.models ?? []).filter((m) => m.origin === 'FIXTURE'), [models])
  const researchDatasets = datasets.filter((d) => d.quality_status !== 'UNUSABLE')
  const evaluation = evaluations?.evaluations.find((e) => e.evaluation_id === evaluationId)

  if (loading && !research && !models) return <Loading label="Loading research evaluation…" />

  const steps = [
    { done: Boolean(research?.research_mode_enabled), label: 'Research mode enabled on the control plane', link: '/research' },
    { done: datasets.length > 0, label: `A dataset exported (${datasets.length} registered, ${researchDatasets.length} not marked UNUSABLE)`, link: '/research' },
    { done: researchModels.length > 0, label: `A research-trained model registered (${researchModels.length})`, link: '/models' },
    { done: (evaluations?.count ?? 0) > 0, label: `A scheduling evaluation report saved (${evaluations?.count ?? 0})`, link: undefined },
  ]

  return (
    <div>
      <PageHeader
        title="Research evaluation"
        description="Model comparison and scheduling-strategy comparison from stored artifacts only. Until real experiments run, this page shows what is missing rather than any chart."
        actions={<Button onClick={() => void load()}><RefreshCw className="size-3.5" /> Refresh</Button>}
      />
      {errors.map((message) => <ErrorState key={message} message={`Unavailable: ${message}`} />)}

      <Section title="Experiment prerequisites" description="Derived from the current control plane state.">
        <ol className="m-0 list-none space-y-1.5 p-0">
          {steps.map((step) => (
            <li key={step.label} className="flex items-center gap-2 text-sm">
              {step.done ? <CheckCircle2 className="size-4 text-ok" aria-label="done" /> : <Circle className="size-4 text-muted-foreground" aria-label="pending" />}
              <span className={step.done ? '' : 'text-muted-foreground'}>{step.label}</span>
              {step.link && !step.done && <Link to={step.link} className="text-xs">open</Link>}
            </li>
          ))}
        </ol>
        <p className="hint mb-0">
          Commands: <code>python -m research.cli generate</code> in the research runner, then{' '}
          <code>python -m app.ml.cli train</code>, <code>python -m app.scheduling.cli tune</code> and{' '}
          <code>python -m app.scheduling.cli evaluate</code> in the backend container. See docs/SETUP_AND_RUN.md.
        </p>
      </Section>

      <Section title="Experiment 2 — model comparison" description="Research-trained models only. Baselines are scored inside each training run and appear in its selection rationale." flush>
        {researchModels.length === 0 ? (
          <div className="p-4">
            <EmptyState message="No research-trained model exists, so there is no model comparison to show." />
          </div>
        ) : (
          <table className="mb-0! border-0!">
            <thead><tr><th>Model</th><th>Type</th><th>Dataset</th><th>Partition</th><th>Avg precision</th><th>ROC-AUC</th><th>Recall</th><th>Precision</th><th>Brier</th></tr></thead>
            <tbody>
              {researchModels.map((m) => (
                <tr key={m.model_id} className={m.model_id === modelId ? 'row-active' : undefined}>
                  <td><button data-ui="link" type="button" className="text-info hover:underline" onClick={() => setModelId(m.model_id)}><code>{m.model_id}</code></button></td>
                  <td>{m.model_type}</td>
                  <td>{m.dataset_version}</td>
                  <td>{m.headline_metrics.partition ?? '—'}</td>
                  <td>{value(m.headline_metrics.average_precision)}</td>
                  <td>{value(m.headline_metrics.roc_auc)}</td>
                  <td>{value(m.headline_metrics.recall)}</td>
                  <td>{value(m.headline_metrics.precision)}</td>
                  <td>{value(m.headline_metrics.brier_score)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {fixtureModels.length > 0 && (
          <p className="hint px-4 pb-3">
            {fixtureModels.length} fixture-trained model(s) are registered and deliberately excluded: they exist to prove the pipeline runs and are not research results.
          </p>
        )}
      </Section>
      {metrics && (
        <div className="mb-4 grid gap-3 xl:grid-cols-2">
          <MetricsPanel title={`${metrics.model_id} — held-out test`} metrics={metrics.test_metrics} />
          <MetricsPanel title={`${metrics.model_id} — validation (optimistic)`} metrics={metrics.validation_metrics} />
        </div>
      )}

      <Section title="Experiments 4 and 5 — scheduling strategies and ablations" description="Saved reports from app.scheduling.cli evaluate.">
        {!evaluations || evaluations.count === 0 ? (
          <EmptyState message={evaluations?.empty_state_message ?? 'No scheduling evaluation has been run.'} />
        ) : (
          <>
            <div className="mb-3 flex flex-wrap items-center gap-3">
              <label className="flex items-center gap-2 text-xs text-muted-foreground">
                Report
                <select value={evaluationId} onChange={(e) => setEvaluationId(e.target.value)}>
                  {evaluations.evaluations.map((entry) => (
                    <option key={entry.evaluation_id} value={entry.evaluation_id}>
                      {entry.evaluation_id} · {entry.dataset_version} · {entry.split}
                    </option>
                  ))}
                </select>
              </label>
              {evaluation && (evaluation.results_are_research_evidence ? (
                <Pill tone="ok">held-out research evidence</Pill>
              ) : (
                <Pill tone="warn" title={evaluation.evidence_note ?? ''}>not research evidence</Pill>
              ))}
              {evaluation && <span className="text-xs text-muted-foreground">created {formatTimestamp(evaluation.created_at)} · model {evaluation.model_id ?? '—'}</span>}
            </div>
            {evaluation && evaluation.summary.length > 0 && (() => {
              const recall = pivot(evaluation.summary, 'recall')
              const dispatch = pivot(evaluation.summary, 'dispatch_recall')
              const efficiency = pivot(evaluation.summary, 'failures_per_hour')
              return (
                <>
                  <div className="grid gap-3 xl:grid-cols-3">
                    <ChartFrame title="Failure detection recall (planned)" caption="Every planned selection counted as executed.">
                      <MultiLine data={recall.data} xKey="budget" series={recall.strategies} xLabel="Budget (share of estimated pool cost)" yLabel="Recall" yDomain={[0, 1]} />
                    </ChartFrame>
                    <ChartFrame title="Recall under the live dispatch rule" caption="Items start only if their estimate fits the remaining observed budget.">
                      <MultiLine data={dispatch.data} xKey="budget" series={dispatch.strategies} xLabel="Budget" yLabel="Recall" yDomain={[0, 1]} />
                    </ChartFrame>
                    <ChartFrame title="Cost efficiency" caption="Confirmed failures found per hour of observed verification time.">
                      <MultiLine data={efficiency.data} xKey="budget" series={efficiency.strategies} xLabel="Budget" yLabel="Failures / hour" />
                    </ChartFrame>
                  </div>
                  <table className="mt-3">
                    <thead><tr><th>Strategy</th><th>Budget</th><th>Recall</th><th>Precision</th><th>Failures / hour</th><th>Dispatch recall</th><th>Dispatch overrun rate</th></tr></thead>
                    <tbody>
                      {evaluation.summary.map((row) => (
                        <tr key={`${row.strategy}-${row.budget_fraction}`}>
                          <td>{row.strategy_label ?? row.strategy}</td>
                          <td>{Math.round(row.budget_fraction * 100)}%</td>
                          <td>{value(row.recall)}</td>
                          <td>{value(row.precision)}</td>
                          <td>{value(row.failures_per_hour)}</td>
                          <td>{value(row.dispatch_recall)}</td>
                          <td>{value(row.dispatch_overrun_rate)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="hint">Means across pools and random seeds. Intervals, budget utilisation and per-run detail are in the report's report.json and results.csv. No superiority claim is made here.</p>
                </>
              )
            })()}
          </>
        )}
      </Section>

      <Section title="Experiments 1, 3 and 6">
        <p className="m-0 text-sm text-muted-foreground">
          Recovery-scenario outcomes, uncertainty-versus-error analysis and timing measurements are compiled from the
          control plane by <code>python -m app.experiments report</code> into Markdown, JSON and CSV. Recorded scenario
          outcomes are visible on <Link to="/research">Research and datasets</Link>; per-run durations on{' '}
          <Link to="/verifications">Recovery verification</Link>.
        </p>
      </Section>
    </div>
  )
}
