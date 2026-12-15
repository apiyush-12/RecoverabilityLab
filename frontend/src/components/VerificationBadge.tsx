import type { CheckStatus, VerificationRunStatus, VerificationStatus } from '../api/types'

// Colour carries meaning here, so the mapping is explicit rather than
// "anything that is not healthy is red". A backup whose verification could
// not run is amber, not red: nothing bad has been proven about it.
const READINESS_KIND: Record<VerificationStatus, string> = {
  UNTESTED: 'muted',
  VERIFYING: 'info',
  VERIFIED: 'ok',
  VERIFICATION_FAILED: 'bad',
  INCONCLUSIVE: 'warn',
}

const READINESS_LABEL: Record<VerificationStatus, string> = {
  UNTESTED: 'Untested',
  VERIFYING: 'Verifying',
  VERIFIED: 'Verified',
  VERIFICATION_FAILED: 'Failed verification',
  INCONCLUSIVE: 'Inconclusive',
}

const RUN_KIND: Record<VerificationRunStatus, string> = {
  QUEUED: 'muted',
  RUNNING: 'info',
  PASSED: 'ok',
  FAILED: 'bad',
  ERROR: 'warn',
  INTERRUPTED: 'warn',
}

const CHECK_KIND: Record<CheckStatus, string> = {
  PASSED: 'ok',
  FAILED: 'bad',
  ERROR: 'warn',
  SKIPPED: 'muted',
}

export function ReadinessBadge({ status }: { status: VerificationStatus }) {
  return (
    <span className={`badge badge-${READINESS_KIND[status] ?? 'muted'}`}>
      {READINESS_LABEL[status] ?? status}
    </span>
  )
}

export function RunStatusBadge({ status }: { status: VerificationRunStatus }) {
  return <span className={`badge badge-${RUN_KIND[status] ?? 'muted'}`}>{status}</span>
}

export function CheckStatusBadge({ status }: { status: CheckStatus }) {
  return <span className={`badge badge-${CHECK_KIND[status] ?? 'muted'}`}>{status}</span>
}

/** Explains in words what a non-passing verdict does and does not claim. */
export function VerdictNote({
  status,
  infrastructureFailure,
}: {
  status: VerificationRunStatus
  infrastructureFailure: boolean
}) {
  if (status === 'PASSED') {
    return (
      <p className="verdict verdict-ok">
        This backup was restored into an isolated environment and worked. It is
        demonstrably recoverable as of this run.
      </p>
    )
  }
  if (status === 'FAILED') {
    return (
      <p className="verdict verdict-bad">
        This is a finding about the backup: it did not survive recovery testing.
      </p>
    )
  }
  if (infrastructureFailure || status === 'ERROR' || status === 'INTERRUPTED') {
    return (
      <p className="verdict verdict-warn">
        The verification environment failed, so this backup was not tested. That is
        not evidence the backup is unrecoverable—only that its recoverability is
        still unknown.
      </p>
    )
  }
  return <p className="verdict verdict-muted">This verification has not finished yet.</p>
}
