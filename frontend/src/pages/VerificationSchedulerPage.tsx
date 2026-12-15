import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  createVerificationPlan,
  createVerificationPolicy,
  getSchedulingCandidates,
  getSchedulingStatus,
  listApplications,
  listSchedulingEvaluations,
  listVerificationPlans,
  listVerificationPolicies,
  updateVerificationPolicy,
} from '../api/controlPlane'
import type {
  Application,
  ExecutionMode,
  FallbackStrategy,
  PlanCreateRequest,
  SchedulingCandidates,
  SchedulingEvaluations,
  SchedulingStatus,
  SchedulingStrategy,
  SelectionMethod,
  VerificationPlan,
  VerificationPolicy,
  VerificationPolicyCreate,
} from '../api/types'
import { formatDuration, formatTimestamp } from '../components/format'
import { PlanStatusBadge, StrategyLabel } from '../components/PlanBadges'
import { formatProbability, formatScore } from '../components/RiskBadge'
import { EmptyState, ErrorState, Loading } from '../components/States'

const STRATEGIES: SchedulingStrategy[] = [
  'UNCERTAINTY_AWARE',
  'RISK_ONLY',
  'RULE_BASED',
  'PERIODIC',
  'NEWEST_FIRST',
  'RANDOM',
]
const FALLBACKS: FallbackStrategy[] = ['RULE_BASED', 'PERIODIC', 'NEWEST_FIRST', 'RANDOM']

// The only fields the policy API accepts; it refuses anything else.
const EDITABLE_POLICY_KEYS = [
  'name',
  'description',
  'enabled',
  'application_scope',
  'scheduling_strategy',
  'fallback_strategy',
  'selection_method',
  'execution_mode',
  'schedule_interval_minutes',
  'verification_budget_seconds',
  'maximum_tests_per_plan',
  'maximum_candidate_count',
  'minimum_estimated_test_cost_seconds',
  'prediction_max_age_minutes',
  'verified_backup_retest_interval_hours',
  'failed_backup_retest_interval_hours',
  'inconclusive_retest_interval_hours',
  'maximum_deferral_hours',
  'risk_weight',
  'uncertainty_weight',
  'dependency_weight',
  'urgency_weight',
  'random_seed',
] as const

function editablePolicy(source: VerificationPolicyCreate): VerificationPolicyCreate {
  const picked: Record<string, unknown> = {}
  for (const key of EDITABLE_POLICY_KEYS) {
    if (key in source) picked[key] = source[key as keyof VerificationPolicyCreate]
  }
  return picked as unknown as VerificationPolicyCreate
}

interface PlanForm {
  policyId: string
  applicationId: string
  strategy: SchedulingStrategy | ''
  selectionMethod: SelectionMethod | ''
  budget: string
  maxTests: string
  riskWeight: string
  uncertaintyWeight: string
  dependencyWeight: string
  urgencyWeight: string
}

const EMPTY_PLAN_FORM: PlanForm = {
  policyId: '',
  applicationId: '',
  strategy: '',
  selectionMethod: '',
  budget: '',
  maxTests: '',
  riskWeight: '',
  uncertaintyWeight: '',
  dependencyWeight: '',
  urgencyWeight: '',
}

function numberOrUndefined(value: string): number | undefined {
  if (value.trim() === '') return undefined
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : undefined
}

function planRequest(form: PlanForm): PlanCreateRequest {
  const request: PlanCreateRequest = {}
  if (form.policyId) request.policy_id = form.policyId
  if (form.applicationId) request.application_scope = [form.applicationId]
  if (form.strategy) request.scheduling_strategy = form.strategy
  if (form.selectionMethod) request.selection_method = form.selectionMethod
  const budget = numberOrUndefined(form.budget)
  if (budget !== undefined) request.verification_budget_seconds = budget
  const maxTests = numberOrUndefined(form.maxTests)
  if (maxTests !== undefined) request.maximum_tests_per_plan = maxTests
  const weights: [keyof PlanCreateRequest, string][] = [
    ['risk_weight', form.riskWeight],
    ['uncertainty_weight', form.uncertaintyWeight],
    ['dependency_weight', form.dependencyWeight],
    ['urgency_weight', form.urgencyWeight],
  ]
  for (const [key, raw] of weights) {
    const value = numberOrUndefined(raw)
    if (value !== undefined) (request as Record<string, unknown>)[key] = value
  }
  return request
}

/** Create or edit a verification policy. Independent of any backup policy. */
function PolicyForm({
  applications,
  editing,
  onSaved,
  onCancel,
}: {
  applications: Application[]
  editing: VerificationPolicy | null
  onSaved: () => void
  onCancel: () => void
}) {
  const [values, setValues] = useState<VerificationPolicyCreate>(() =>
    editing
      ? editablePolicy({ ...editing, description: editing.description ?? '' })
      : {
          name: '',
          enabled: false,
          scheduling_strategy: 'UNCERTAINTY_AWARE',
          fallback_strategy: 'RULE_BASED',
          selection_method: 'GREEDY',
          execution_mode: 'MANUAL_APPROVAL',
          schedule_interval_minutes: 1440,
          verification_budget_seconds: 3600,
          maximum_tests_per_plan: 5,
          maximum_candidate_count: 100,
          minimum_estimated_test_cost_seconds: 60,
          prediction_max_age_minutes: 1440,
          verified_backup_retest_interval_hours: 720,
          failed_backup_retest_interval_hours: 24,
          inconclusive_retest_interval_hours: 6,
          maximum_deferral_hours: 168,
          risk_weight: 1,
          uncertainty_weight: 0.5,
          dependency_weight: 0.25,
          urgency_weight: 0.25,
          random_seed: 42,
          application_scope: null,
        },
  )
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const set = <K extends keyof VerificationPolicyCreate>(key: K, value: VerificationPolicyCreate[K]) =>
    setValues((current) => ({ ...current, [key]: value }))

  const numeric = (key: keyof VerificationPolicyCreate, label: string, step = '1') => (
    <label>
      {label}
      <input
        type="number"
        step={step}
        value={(values[key] as number | undefined) ?? ''}
        onChange={(e) => set(key, Number(e.target.value) as never)}
      />
    </label>
  )

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setSaving(true)
    setError(null)
    try {
      const payload = editablePolicy(values)
      if (!payload.description) payload.description = null
      if (editing) {
        await updateVerificationPolicy(editing.policy_id, {
          ...payload,
          application_scope: payload.application_scope ?? null,
        })
      } else {
        await createVerificationPolicy(payload)
      }
      onSaved()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setSaving(false)
    }
  }

  const scope = values.application_scope?.[0] ?? ''

  return (
    <form className="panel" onSubmit={(e) => void submit(e)}>
      <h3>{editing ? `Edit ${editing.policy_id}` : 'New verification policy'}</h3>
      <p className="hint">
        Separate from the backup policy: a scheduled backup never implies a scheduled
        restore test. Default weights are development defaults, not tuned values.
      </p>
      <div className="form-grid">
        <label>
          Name
          <input value={values.name} required maxLength={120}
                 onChange={(e) => set('name', e.target.value)} />
        </label>
        <label>
          Application scope
          <select value={scope}
                  onChange={(e) => set('application_scope', e.target.value ? [e.target.value] : null)}>
            <option value="">All registered (non-research) applications</option>
            {applications.map((app) => (
              <option key={app.application_id} value={app.application_id}>
                {app.application_id}
              </option>
            ))}
          </select>
        </label>
        <label>
          Strategy
          <select value={values.scheduling_strategy}
                  onChange={(e) => set('scheduling_strategy', e.target.value as SchedulingStrategy)}>
            {STRATEGIES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label>
          Fallback when no model is available
          <select value={values.fallback_strategy}
                  onChange={(e) => set('fallback_strategy', e.target.value as FallbackStrategy)}>
            {FALLBACKS.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label>
          Execution mode
          <select value={values.execution_mode}
                  onChange={(e) => set('execution_mode', e.target.value as ExecutionMode)}>
            <option value="MANUAL_APPROVAL">MANUAL_APPROVAL (default)</option>
            <option value="AUTOMATIC">AUTOMATIC (needs the deployment switch)</option>
          </select>
        </label>
        <label>
          Selection method
          <select value={values.selection_method}
                  onChange={(e) => set('selection_method', e.target.value as SelectionMethod)}>
            <option value="GREEDY">GREEDY (utility per second)</option>
            <option value="KNAPSACK">KNAPSACK (exact, integerised costs)</option>
          </select>
        </label>
        {numeric('schedule_interval_minutes', 'Scheduling frequency (minutes)')}
        {numeric('verification_budget_seconds', 'Testing budget (seconds)')}
        {numeric('maximum_tests_per_plan', 'Maximum tests per plan')}
        {numeric('maximum_candidate_count', 'Maximum candidates considered')}
        {numeric('minimum_estimated_test_cost_seconds', 'Minimum estimated cost (seconds)')}
        {numeric('prediction_max_age_minutes', 'Prediction freshness (minutes)')}
        {numeric('verified_backup_retest_interval_hours', 'Retest verified after (hours)')}
        {numeric('failed_backup_retest_interval_hours', 'Retest failed after (hours)')}
        {numeric('inconclusive_retest_interval_hours', 'Retest inconclusive after (hours)')}
        {numeric('maximum_deferral_hours', 'Maximum deferral of untested (hours)')}
        {numeric('risk_weight', 'Risk weight', '0.05')}
        {numeric('uncertainty_weight', 'Uncertainty weight', '0.05')}
        {numeric('dependency_weight', 'Dependency weight', '0.05')}
        {numeric('urgency_weight', 'Urgency weight', '0.05')}
        {numeric('random_seed', 'Random seed (RANDOM strategy)')}
        <label className="checkbox-label">
          <input type="checkbox" checked={Boolean(values.enabled)}
                 onChange={(e) => set('enabled', e.target.checked)} />
          Enable periodic plan generation
        </label>
      </div>
      {error && <p className="form-error">{error}</p>}
      <div className="form-actions">
        <button type="submit" className="primary" disabled={saving}>
          {saving ? 'Saving…' : 'Save policy'}
        </button>
        <button type="button" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}

export function VerificationSchedulerPage() {
  const navigate = useNavigate()
  const [status, setStatus] = useState<SchedulingStatus | null>(null)
  const [policies, setPolicies] = useState<VerificationPolicy[]>([])
  const [applications, setApplications] = useState<Application[]>([])
  const [plans, setPlans] = useState<VerificationPlan[]>([])
  const [candidates, setCandidates] = useState<SchedulingCandidates | null>(null)
  const [evaluations, setEvaluations] = useState<SchedulingEvaluations | null>(null)
  const [form, setForm] = useState<PlanForm>(EMPTY_PLAN_FORM)
  const [editing, setEditing] = useState<VerificationPolicy | null | 'new'>(null)
  const [loading, setLoading] = useState(true)
  const [generating, setGenerating] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [s, p, a, history, evals] = await Promise.all([
        getSchedulingStatus(),
        listVerificationPolicies(),
        listApplications(),
        listVerificationPlans(),
        listSchedulingEvaluations(),
      ])
      setStatus(s)
      setPolicies(p)
      setApplications(a)
      setPlans(history)
      setEvaluations(evals)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  const loadCandidates = useCallback(async () => {
    try {
      setCandidates(
        await getSchedulingCandidates({
          policyId: form.policyId || undefined,
          applicationId: form.applicationId || undefined,
        }),
      )
    } catch (err) {
      setCandidates(null)
      setActionError((err as Error).message)
    }
  }, [form.policyId, form.applicationId])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    void loadCandidates()
  }, [loadCandidates])

  const generate = async (event: FormEvent) => {
    event.preventDefault()
    setGenerating(true)
    setActionError(null)
    try {
      const plan = await createVerificationPlan(planRequest(form))
      navigate(`/scheduling/plans/${plan.plan_id}`)
    } catch (err) {
      setActionError((err as Error).message)
    } finally {
      setGenerating(false)
    }
  }

  const updateForm = (key: keyof PlanForm, value: string) =>
    setForm((current) => ({ ...current, [key]: value }))

  if (loading && !status) return <Loading label="Loading verification scheduler…" />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />
  if (!status) return <EmptyState message="Scheduler status is unavailable." />

  const selectedPolicy = policies.find((p) => p.policy_id === form.policyId)

  return (
    <section>
      <div className="page-header">
        <div>
          <h1>Verification scheduler</h1>
          <p className="page-sub">
            Chooses which completed backups to restore and test within a verification
            budget, then runs the selected ones through the isolated recovery
            environment. A selection is a reason to test; only the verification result
            says whether a backup recovers.
          </p>
        </div>
        <button type="button" onClick={() => { void load(); void loadCandidates() }}>
          Refresh
        </button>
      </div>

      <div className="summary-row">
        <div>
          <span className="summary-label">Operational model</span>
          <strong>
            {status.model_status === 'AVAILABLE' ? (
              <span className="badge badge-ok">{status.model_version}</span>
            ) : (
              <span className="badge badge-warn">MODEL_UNAVAILABLE</span>
            )}
          </strong>
        </div>
        <div>
          <span className="summary-label">Eligible backups (defaults)</span>
          <strong>{status.default_eligible_candidate_count}</strong>
        </div>
        <div>
          <span className="summary-label">Policies</span>
          <strong>
            {status.policy_count} ({status.enabled_policy_count} enabled)
          </strong>
        </div>
        <div>
          <span className="summary-label">Scheduler thread</span>
          <strong>{status.verification_scheduler_enabled ? 'enabled' : 'disabled'}</strong>
        </div>
        <div>
          <span className="summary-label">Automatic execution</span>
          <strong>{status.automatic_execution_allowed ? 'allowed' : 'disabled'}</strong>
        </div>
      </div>

      {status.model_status !== 'AVAILABLE' && (
        <p className="environment-note">
          MODEL_UNAVAILABLE: {status.model_unavailable_reason} Plans that request a
          model-based strategy fall back to the configured non-ML strategy, and are
          labelled as such. No failure probabilities are invented.
        </p>
      )}

      <h2>Generate a verification plan</h2>
      <form className="panel" onSubmit={(e) => void generate(e)}>
        <div className="form-grid">
          <label>
            Policy
            <select value={form.policyId} onChange={(e) => updateForm('policyId', e.target.value)}>
              <option value="">Development defaults</option>
              {policies.map((p) => (
                <option key={p.policy_id} value={p.policy_id}>
                  {p.policy_id} — {p.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Application scope
            <select value={form.applicationId}
                    onChange={(e) => updateForm('applicationId', e.target.value)}>
              <option value="">As configured</option>
              {applications.map((app) => (
                <option key={app.application_id} value={app.application_id}>
                  {app.application_id}
                </option>
              ))}
            </select>
          </label>
          <label>
            Strategy
            <select value={form.strategy}
                    onChange={(e) => updateForm('strategy', e.target.value)}>
              <option value="">
                As configured ({selectedPolicy?.scheduling_strategy ?? 'UNCERTAINTY_AWARE'})
              </option>
              {status.strategies.map((s) => (
                <option key={s.strategy} value={s.strategy} title={s.description}>
                  {s.strategy}{s.requires_model ? ' (needs model)' : ''}
                </option>
              ))}
            </select>
          </label>
          <label>
            Selection method
            <select value={form.selectionMethod}
                    onChange={(e) => updateForm('selectionMethod', e.target.value)}>
              <option value="">As configured</option>
              <option value="GREEDY">GREEDY</option>
              <option value="KNAPSACK">KNAPSACK</option>
            </select>
          </label>
          <label>
            Verification budget (seconds)
            <input type="number" min={60} max={status.limits.max_budget_seconds}
                   placeholder={String(selectedPolicy?.verification_budget_seconds ?? 3600)}
                   value={form.budget} onChange={(e) => updateForm('budget', e.target.value)} />
          </label>
          <label>
            Maximum tests
            <input type="number" min={1} max={status.limits.max_tests_per_plan}
                   placeholder={String(selectedPolicy?.maximum_tests_per_plan ?? 5)}
                   value={form.maxTests} onChange={(e) => updateForm('maxTests', e.target.value)} />
          </label>
          <label>
            Risk weight
            <input type="number" step="0.05" min={0} max={10}
                   placeholder={String(selectedPolicy?.risk_weight ?? 1)}
                   value={form.riskWeight} onChange={(e) => updateForm('riskWeight', e.target.value)} />
          </label>
          <label>
            Uncertainty weight
            <input type="number" step="0.05" min={0} max={10}
                   placeholder={String(selectedPolicy?.uncertainty_weight ?? 0.5)}
                   value={form.uncertaintyWeight}
                   onChange={(e) => updateForm('uncertaintyWeight', e.target.value)} />
          </label>
          <label>
            Dependency weight
            <input type="number" step="0.05" min={0} max={10}
                   placeholder={String(selectedPolicy?.dependency_weight ?? 0.25)}
                   value={form.dependencyWeight}
                   onChange={(e) => updateForm('dependencyWeight', e.target.value)} />
          </label>
          <label>
            Urgency weight
            <input type="number" step="0.05" min={0} max={10}
                   placeholder={String(selectedPolicy?.urgency_weight ?? 0.25)}
                   value={form.urgencyWeight}
                   onChange={(e) => updateForm('urgencyWeight', e.target.value)} />
          </label>
        </div>
        {actionError && <p className="form-error">{actionError}</p>}
        <div className="form-actions">
          <button type="submit" className="primary" disabled={generating}>
            {generating ? 'Generating…' : 'Generate plan (preview)'}
          </button>
          <button type="button" onClick={() => setForm(EMPTY_PLAN_FORM)}>Reset</button>
        </div>
      </form>

      <h2>Candidates</h2>
      {candidates ? (
        <>
          <p className="hint">
            {candidates.eligible_count} eligible, {candidates.excluded_count} excluded,{' '}
            {candidates.incomplete_backup_count} not complete. {candidates.note}
          </p>
          {candidates.eligible.length === 0 ? (
            <EmptyState message="No completed backup is eligible for verification under this configuration." />
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Backup</th>
                  <th>Application</th>
                  <th>Verification</th>
                  <th>Failure probability</th>
                  <th>Uncertainty</th>
                  <th>Estimated cost</th>
                  <th>Urgency</th>
                  <th>Why eligible</th>
                </tr>
              </thead>
              <tbody>
                {candidates.eligible.map((c) => (
                  <tr key={c.backup_id}>
                    <td><Link to={`/backups/${c.backup_id}`}><code>{c.backup_id}</code></Link></td>
                    <td>{c.application_id}</td>
                    <td>{c.verification_status}</td>
                    <td>
                      {c.failure_probability === null ? (
                        <span className="hint">{c.prediction_status ?? 'no stored prediction'}</span>
                      ) : (
                        formatProbability(c.failure_probability)
                      )}
                    </td>
                    <td>{formatScore(c.uncertainty_score)}</td>
                    <td>
                      {formatDuration(c.estimated_cost_seconds)}
                      <div className="hint">{c.cost_estimation_method}</div>
                    </td>
                    <td>
                      {formatScore(c.urgency_score)}
                      {c.overdue && <span className="badge badge-warn"> overdue</span>}
                    </td>
                    <td className="detail-cell">{c.eligibility_reasons.join(', ')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {candidates.excluded.length > 0 && (
            <details>
              <summary>Excluded backups ({candidates.excluded.length})</summary>
              <table>
                <thead>
                  <tr><th>Backup</th><th>Verification</th><th>Exclusion reasons</th></tr>
                </thead>
                <tbody>
                  {candidates.excluded.map((c) => (
                    <tr key={c.backup_id}>
                      <td><code>{c.backup_id}</code></td>
                      <td>{c.verification_status}</td>
                      <td className="detail-cell">{c.exclusion_reasons.join(', ')}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          )}
        </>
      ) : (
        <Loading label="Loading candidates…" />
      )}

      <h2>Verification policies</h2>
      {editing ? (
        <PolicyForm
          key={editing === 'new' ? 'new' : editing.policy_id}
          applications={applications}
          editing={editing === 'new' ? null : editing}
          onSaved={() => { setEditing(null); void load() }}
          onCancel={() => setEditing(null)}
        />
      ) : (
        <div className="form-actions">
          <button type="button" onClick={() => setEditing('new')}>New policy</button>
        </div>
      )}
      {policies.length === 0 ? (
        <EmptyState message="No verification policy yet. Plans can still be generated from the development defaults." />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Policy</th>
              <th>Strategy</th>
              <th>Budget</th>
              <th>Max tests</th>
              <th>Frequency</th>
              <th>Mode</th>
              <th>Enabled</th>
              <th>Last scheduled</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {policies.map((p) => (
              <tr key={p.policy_id}>
                <td><code>{p.policy_id}</code> {p.name}</td>
                <td>{p.scheduling_strategy}<div className="hint">fallback {p.fallback_strategy}</div></td>
                <td>{formatDuration(p.verification_budget_seconds)}</td>
                <td>{p.maximum_tests_per_plan}</td>
                <td>every {p.schedule_interval_minutes} min</td>
                <td>
                  {p.execution_mode}
                  {p.execution_mode === 'AUTOMATIC' && !p.automatic_execution_effective && (
                    <div className="hint">deployment switch off: plans wait for approval</div>
                  )}
                </td>
                <td>{p.enabled ? <span className="badge badge-ok">yes</span> : <span className="badge badge-muted">no</span>}</td>
                <td>{formatTimestamp(p.last_scheduled_at)}</td>
                <td><button type="button" onClick={() => setEditing(p)}>Edit</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h2>Execution history</h2>
      {plans.length === 0 ? (
        <EmptyState message="No verification plan has been generated yet." />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Plan</th>
              <th>Created</th>
              <th>Strategy</th>
              <th>Status</th>
              <th>Selected</th>
              <th>Completed</th>
              <th>Passed / failed / inconclusive</th>
              <th>Budget</th>
              <th>Estimated</th>
              <th>Actual</th>
              <th>Overrun</th>
            </tr>
          </thead>
          <tbody>
            {plans.map((plan) => (
              <tr key={plan.plan_id}>
                <td><Link to={`/scheduling/plans/${plan.plan_id}`}><code>{plan.plan_id}</code></Link></td>
                <td>{formatTimestamp(plan.created_at)}</td>
                <td><StrategyLabel plan={plan} /></td>
                <td><PlanStatusBadge status={plan.status} /></td>
                <td>{plan.selected_count}</td>
                <td>{plan.completed_count}</td>
                <td>{plan.passed_count} / {plan.failed_count} / {plan.inconclusive_count}</td>
                <td>{formatDuration(plan.budget_seconds)}</td>
                <td>{formatDuration(plan.estimated_used_seconds)}</td>
                <td>{formatDuration(plan.actual_consumed_seconds)}</td>
                <td>
                  {plan.budget_overrun_seconds > 0 ? (
                    <span className="badge badge-bad">{formatDuration(plan.budget_overrun_seconds)}</span>
                  ) : '—'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h2>Research evaluation</h2>
      {!evaluations || evaluations.count === 0 ? (
        <EmptyState
          message={
            evaluations?.empty_state_message ??
            'No scheduling evaluation has been run.'
          }
        />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Evaluation</th>
              <th>Dataset</th>
              <th>Split</th>
              <th>Model</th>
              <th>Evidence</th>
              <th>Created</th>
            </tr>
          </thead>
          <tbody>
            {evaluations.evaluations.map((entry) => (
              <tr key={entry.evaluation_id}>
                <td><code>{entry.evaluation_id}</code></td>
                <td>{entry.dataset_version ?? '—'}</td>
                <td>{entry.split ?? '—'}</td>
                <td>{entry.model_id ?? '—'}</td>
                <td>
                  {entry.results_are_research_evidence ? (
                    <span className="badge badge-ok">held-out research</span>
                  ) : (
                    <span className="badge badge-warn" title={entry.evidence_note ?? ''}>not research evidence</span>
                  )}
                </td>
                <td>{formatTimestamp(entry.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}
