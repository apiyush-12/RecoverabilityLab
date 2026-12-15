import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  approveVerificationPlan,
  cancelVerificationPlan,
  executeVerificationPlan,
  getVerificationPlan,
  getVerificationPlanItems,
  getVerificationPlanReport,
} from '../api/controlPlane'
import type { PlanItem, PlanReport, VerificationPlanDetail } from '../api/types'
import { formatDuration, formatTimestamp } from '../components/format'
import { PlanStatusBadge, StrategyLabel } from '../components/PlanBadges'
import { formatProbability, formatScore } from '../components/RiskBadge'
import { EmptyState, ErrorState, Loading } from '../components/States'

const POLL_INTERVAL_MS = 5000

function Reasons({ item }: { item: PlanItem }) {
  const reasons = item.explanation.reasons ?? []
  if (!reasons.length) return <span className="hint">{item.decision_reasons.join(', ')}</span>
  return (
    <ul className="plain-list">
      {reasons.map((reason) => (
        <li key={reason.code} title={reason.code}>{reason.text}</li>
      ))}
    </ul>
  )
}

function outcomeBadge(outcome: string | null) {
  if (!outcome) return '—'
  const cls =
    outcome === 'PASSED' ? 'badge badge-ok' : outcome === 'FAILED' ? 'badge badge-bad' : 'badge badge-warn'
  const label = outcome === 'ERROR' || outcome === 'INTERRUPTED' ? `${outcome} (inconclusive)` : outcome
  return <span className={cls}>{label}</span>
}

export function VerificationPlanDetailPage() {
  const { planId = '' } = useParams()
  const [plan, setPlan] = useState<VerificationPlanDetail | null>(null)
  const [items, setItems] = useState<PlanItem[]>([])
  const [report, setReport] = useState<PlanReport | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const load = useCallback(
    async (spinner = true) => {
      if (spinner) setLoading(true)
      setError(null)
      try {
        const [p, list, r] = await Promise.all([
          getVerificationPlan(planId),
          getVerificationPlanItems(planId),
          getVerificationPlanReport(planId),
        ])
        setPlan(p)
        setItems(list.items)
        setReport(r)
      } catch (err) {
        setError((err as Error).message)
      } finally {
        setLoading(false)
      }
    },
    [planId],
  )

  useEffect(() => {
    void load()
  }, [load])

  const active = plan?.status === 'RUNNING' || items.some((i) => i.execution_status === 'DISPATCHED')
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => void load(false), POLL_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [active, load])

  const act = async (action: (id: string) => Promise<unknown>) => {
    setBusy(true)
    setActionError(null)
    try {
      await action(planId)
      await load(false)
    } catch (err) {
      setActionError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (loading && !plan) return <Loading label="Loading plan…" />
  if (error) return <ErrorState message={error} onRetry={() => void load()} />
  if (!plan) return <EmptyState message="Plan not found." />

  const selected = items.filter((i) => i.decision === 'SELECTED')
  const deferred = items.filter((i) => i.decision === 'DEFERRED')
  const excluded = items.filter((i) => i.decision === 'EXCLUDED')
  const canApprove = plan.status === 'DRAFT' && plan.selected_count > 0
  const canExecute = plan.status === 'APPROVED' || plan.status === 'INTERRUPTED'
  const canCancel = ['DRAFT', 'APPROVED', 'RUNNING', 'INTERRUPTED'].includes(plan.status)

  return (
    <section>
      <div className="page-header">
        <div>
          <h1>Verification plan <code>{plan.plan_id}</code></h1>
          <p className="page-sub">
            <Link to="/scheduling">Verification scheduler</Link> · {plan.trigger_type.toLowerCase()} plan
            generated {formatTimestamp(plan.created_at)}
          </p>
        </div>
        <div className="header-actions">
          <button type="button" className="primary" disabled={!canApprove || busy}
                  onClick={() => void act(approveVerificationPlan)}>
            Approve
          </button>
          <button type="button" className="primary" disabled={!canExecute || busy}
                  onClick={() => void act(executeVerificationPlan)}>
            {plan.status === 'INTERRUPTED' ? 'Resume' : 'Execute'}
          </button>
          <button type="button" className="danger" disabled={!canCancel || busy}
                  onClick={() => void act(cancelVerificationPlan)}>
            Cancel
          </button>
          <button type="button" disabled={busy} onClick={() => void load()}>Refresh</button>
        </div>
      </div>

      {actionError && <ErrorState message={actionError} />}
      {plan.fallback_used && (
        <p className="environment-note">
          Fallback plan: requested {plan.requested_strategy}, ranked by {plan.actual_strategy}.{' '}
          {plan.fallback_reason} This plan is not AI-generated.
        </p>
      )}

      <div className="panel">
        <dl className="detail-list">
          <dt>Status</dt>
          <dd><PlanStatusBadge status={plan.status} /> {plan.status_detail}</dd>
          <dt>Strategy</dt>
          <dd><StrategyLabel plan={plan} /></dd>
          <dt>Model</dt>
          <dd>{plan.model_version ?? '—'} ({plan.model_status})</dd>
          <dt>Selection method</dt>
          <dd>{plan.selection_method}{plan.random_seed !== null ? `, seed ${plan.random_seed}` : ''}</dd>
          <dt>Execution mode</dt>
          <dd>{plan.execution_mode}</dd>
          <dt>Candidates</dt>
          <dd>
            {plan.eligible_count} eligible: {plan.selected_count} selected, {plan.deferred_count}{' '}
            deferred; {plan.excluded_count} excluded
          </dd>
          <dt>Configuration</dt>
          <dd><code>{plan.configuration_version}</code> · scheduler {plan.scheduler_version}</dd>
        </dl>
      </div>

      <div className="summary-row">
        <div>
          <span className="summary-label">Budget</span>
          <strong>{formatDuration(plan.budget_seconds)}</strong>
        </div>
        <div>
          <span className="summary-label">Estimated total</span>
          <strong>{formatDuration(plan.estimated_used_seconds)}</strong>
        </div>
        <div>
          <span className="summary-label">Actual consumed</span>
          <strong>{formatDuration(plan.actual_consumed_seconds)}</strong>
        </div>
        <div>
          <span className="summary-label">Remaining (execution)</span>
          <strong>{formatDuration(Math.max(plan.remaining_execution_seconds, 0))}</strong>
        </div>
        <div>
          <span className="summary-label">Overrun</span>
          <strong>
            {plan.budget_overrun_seconds > 0 ? (
              <span className="badge badge-bad">{formatDuration(plan.budget_overrun_seconds)}</span>
            ) : 'none'}
          </strong>
        </div>
        <div>
          <span className="summary-label">Passed / failed / inconclusive / skipped</span>
          <strong>
            {plan.passed_count} / {plan.failed_count} / {plan.inconclusive_count} / {plan.skipped_count}
          </strong>
        </div>
      </div>
      {report && <p className="hint">{String(report.budget.enforcement_note ?? '')}</p>}

      <h2>Selected, in execution order</h2>
      {selected.length === 0 ? (
        <EmptyState message="Nothing was selected. See deferred and excluded backups below." />
      ) : (
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Backup</th>
              <th>Failure probability</th>
              <th>Uncertainty</th>
              <th>Criticality</th>
              <th>Priority</th>
              <th>Estimated</th>
              <th>Actual</th>
              <th>Execution</th>
              <th>Verification</th>
              <th>Why selected</th>
            </tr>
          </thead>
          <tbody>
            {selected.map((item) => (
              <tr key={item.item_id}>
                <td>{item.selection_rank}</td>
                <td><Link to={`/backups/${item.backup_id}`}><code>{item.backup_id}</code></Link></td>
                <td>
                  {item.failure_probability === null ? (
                    <span className="hint">{plan.ai_assisted ? item.prediction_status ?? 'unavailable' : 'not used'}</span>
                  ) : formatProbability(item.failure_probability)}
                </td>
                <td>{formatScore(item.uncertainty_score)}</td>
                <td>{item.criticality_label ?? '—'}</td>
                <td>{item.priority_score === null ? '—' : item.priority_score.toExponential(3)}</td>
                <td>{formatDuration(item.estimated_cost_seconds)}</td>
                <td>{formatDuration(item.actual_cost_seconds)}</td>
                <td>
                  {item.execution_status}
                  {item.execution_detail && <div className="hint">{item.execution_detail}</div>}
                </td>
                <td>
                  {item.verification_id ? (
                    <Link to={`/verifications/${item.verification_id}`}>{item.verification_id}</Link>
                  ) : '—'}{' '}
                  {outcomeBadge(item.verification_outcome)}
                </td>
                <td className="detail-cell"><Reasons item={item} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h2>Deferred</h2>
      <p className="hint">
        Deferral is not evidence that a backup is healthy; it may simply not fit this budget window.
      </p>
      {deferred.length === 0 ? (
        <EmptyState message="No backup was deferred." />
      ) : (
        <table>
          <thead>
            <tr>
              <th>Rank</th>
              <th>Backup</th>
              <th>Failure probability</th>
              <th>Uncertainty</th>
              <th>Estimated cost</th>
              <th>Why deferred</th>
            </tr>
          </thead>
          <tbody>
            {deferred.map((item) => (
              <tr key={item.item_id}>
                <td>{item.candidate_rank}</td>
                <td><code>{item.backup_id}</code></td>
                <td>{formatProbability(item.failure_probability)}</td>
                <td>{formatScore(item.uncertainty_score)}</td>
                <td>{formatDuration(item.estimated_cost_seconds)}</td>
                <td className="detail-cell"><Reasons item={item} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h2>Excluded</h2>
      {excluded.length === 0 ? (
        <EmptyState message="No backup was excluded." />
      ) : (
        <table>
          <thead>
            <tr><th>Backup</th><th>Verification at planning</th><th>Reason</th></tr>
          </thead>
          <tbody>
            {excluded.map((item) => (
              <tr key={item.item_id}>
                <td><code>{item.backup_id}</code></td>
                <td>{item.verification_status_at_planning ?? '—'}</td>
                <td className="detail-cell"><Reasons item={item} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {report && (
        <>
          <h2>Notes</h2>
          <ul className="plain-list">
            {report.notes.map((note) => <li key={note}>{note}</li>)}
          </ul>
        </>
      )}
    </section>
  )
}
