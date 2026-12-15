import type { PlanStatus, VerificationPlan } from '../api/types'

const PLAN_STATUS_CLASS: Record<PlanStatus, string> = {
  DRAFT: 'badge badge-muted',
  APPROVED: 'badge badge-info',
  RUNNING: 'badge badge-info',
  COMPLETED: 'badge badge-ok',
  PARTIALLY_COMPLETED: 'badge badge-warn',
  FAILED: 'badge badge-bad',
  CANCELLED: 'badge badge-muted',
  INTERRUPTED: 'badge badge-warn',
}

export function PlanStatusBadge({ status }: { status: PlanStatus }) {
  return <span className={PLAN_STATUS_CLASS[status] ?? 'badge badge-muted'}>{status}</span>
}

/** Always shows the strategy that actually ranked the plan, and any fallback. */
export function StrategyLabel({ plan }: { plan: VerificationPlan }) {
  return (
    <>
      {plan.actual_strategy}
      {plan.fallback_used ? (
        <div className="hint">fallback for {plan.requested_strategy} ({plan.model_status})</div>
      ) : (
        <div className="hint">{plan.ai_assisted ? `model ${plan.model_version}` : 'no model used'}</div>
      )}
    </>
  )
}
