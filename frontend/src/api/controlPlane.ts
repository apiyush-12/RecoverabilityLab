import { CONTROL_PLANE_BASE_URL, request } from './client'
import type {
  Application,
  ApplicationCreate,
  ApplicationUpdate,
  Backup,
  BackupAccepted,
  BackupListItem,
  BackupManifest,
  BackupPolicy,
  BackupPolicyUpdate,
  BackupStatistics,
  ConnectionOptions,
  ConnectionTestResult,
  ControlPlaneHealth,
  DatasetQuality,
  DatasetVersion,
  Job,
  JobDetail,
  JobLog,
  BackupPredictions,
  MLStatus,
  ModelComparison,
  ModelDetail,
  ModelList,
  ModelMetrics,
  Prediction,
  PredictionFeed,
  RecoveryEnvironment,
  PlanCreateRequest,
  PlanItemList,
  PlanReport,
  ResearchRun,
  ResearchScenario,
  ResearchStatus,
  SchedulingCandidates,
  SchedulingEvaluations,
  SchedulingStatus,
  SystemStatus,
  VerificationPlan,
  VerificationPlanDetail,
  VerificationPolicy,
  VerificationPolicyCreate,
  VerificationPolicyUpdate,
  VerificationAccepted,
  VerificationCheck,
  VerificationReport,
  VerificationRun,
  VerificationRunListItem,
  VerificationStatistics,
} from './types'

const api = <T>(path: string, init?: RequestInit) =>
  request<T>(CONTROL_PLANE_BASE_URL, `/api/v1${path}`, init)

export const getHealth = () => api<ControlPlaneHealth>('/health')

export const getSystemStatus = () => api<SystemStatus>('/system/status')

export const listApplications = () => api<Application[]>('/applications')

export const getConnectionOptions = () =>
  api<ConnectionOptions>('/applications/connection-options')

export const getApplication = (id: string) => api<Application>(`/applications/${id}`)

export const createApplication = (payload: ApplicationCreate) =>
  api<Application>('/applications', { method: 'POST', body: JSON.stringify(payload) })

export const updateApplication = (id: string, payload: ApplicationUpdate) =>
  api<Application>(`/applications/${id}`, { method: 'PATCH', body: JSON.stringify(payload) })

export const deleteApplication = (id: string) =>
  api<void>(`/applications/${id}`, { method: 'DELETE' })

export const testConnection = (id: string) =>
  api<ConnectionTestResult>(`/applications/${id}/test-connection`, { method: 'POST' })

export const getApplicationHealth = (id: string) =>
  api<ConnectionTestResult>(`/applications/${id}/health`)

// ---- Phase 2: backups, jobs and policies ----

export const createBackup = (applicationId: string) =>
  api<BackupAccepted>(`/applications/${applicationId}/backups`, {
    method: 'POST',
    body: JSON.stringify({ backup_type: 'FULL' }),
  })

export const listBackups = (params: { applicationId?: string; status?: string } = {}) => {
  const query = new URLSearchParams()
  if (params.applicationId) query.set('application_id', params.applicationId)
  if (params.status) query.set('status', params.status)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return api<BackupListItem[]>(`/backups${suffix}`)
}

export const getBackup = (backupId: string) => api<Backup>(`/backups/${backupId}`)

export const getBackupManifest = (backupId: string) =>
  api<BackupManifest>(`/backups/${backupId}/manifest`)

export const getBackupLogs = (backupId: string) => api<JobLog[]>(`/backups/${backupId}/logs`)

export const getBackupStatistics = () => api<BackupStatistics>('/backups/statistics')

export const listJobs = (params: { applicationId?: string; state?: string } = {}) => {
  const query = new URLSearchParams()
  if (params.applicationId) query.set('application_id', params.applicationId)
  if (params.state) query.set('state', params.state)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return api<Job[]>(`/jobs${suffix}`)
}

export const getJob = (jobId: string) => api<JobDetail>(`/jobs/${jobId}`)

export const getJobLogs = (jobId: string) => api<JobLog[]>(`/jobs/${jobId}/logs`)

export const getBackupPolicy = (applicationId: string) =>
  api<BackupPolicy>(`/applications/${applicationId}/backup-policy`)

export const putBackupPolicy = (applicationId: string, payload: BackupPolicyUpdate) =>
  api<BackupPolicy>(`/applications/${applicationId}/backup-policy`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

// ---- Phase 3: recovery verification ----

export const verifyBackup = (backupId: string) =>
  api<VerificationAccepted>(`/backups/${backupId}/verify`, {
    method: 'POST',
    body: JSON.stringify({ trigger_type: 'MANUAL' }),
  })

// Full history for one backup. Runs are never overwritten, so a backup that
// verified last week and fails today shows both.
export const listBackupVerifications = (backupId: string) =>
  api<VerificationRun[]>(`/backups/${backupId}/verifications`)

export const listVerifications = (
  params: { applicationId?: string; status?: string } = {},
) => {
  const query = new URLSearchParams()
  if (params.applicationId) query.set('application_id', params.applicationId)
  if (params.status) query.set('status', params.status)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return api<VerificationRunListItem[]>(`/verifications${suffix}`)
}

export const getVerification = (verificationId: string) =>
  api<VerificationRun>(`/verifications/${verificationId}`)

export const getVerificationChecks = (verificationId: string) =>
  api<VerificationCheck[]>(`/verifications/${verificationId}/checks`)

export const getVerificationReport = (verificationId: string) =>
  api<VerificationReport>(`/verifications/${verificationId}/report`)

export const getVerificationStatistics = () =>
  api<VerificationStatistics>('/verifications/statistics')

export const getRecoveryEnvironment = () =>
  api<RecoveryEnvironment>('/verifications/environment')

// --- Phase 4: research dataset generation ---------------------------------
// Read-only. Dataset generation is driven by the research CLI, not the
// browser: a generation run writes to disposable research infrastructure and
// needs a token the frontend deliberately does not hold.

export const getResearchStatus = () => api<ResearchStatus>('/research/status')

export const listResearchRuns = () => api<ResearchRun[]>('/research/runs')

export const getResearchRun = (runId: string) =>
  api<ResearchRun>(`/research/runs/${encodeURIComponent(runId)}`)

export const listResearchScenarios = (runId: string) =>
  api<ResearchScenario[]>(`/research/runs/${encodeURIComponent(runId)}/scenarios`)

export const listDatasets = () => api<DatasetVersion[]>('/research/datasets')

export const getDatasetQuality = (datasetId: string) =>
  api<DatasetQuality>(`/research/datasets/${encodeURIComponent(datasetId)}/quality`)

/** Direct download URL for one exported dataset file. */
export const datasetDownloadUrl = (datasetId: string, filename: string) =>
  `${CONTROL_PLANE_BASE_URL}/api/v1/research/datasets/${encodeURIComponent(
    datasetId,
  )}/download?filename=${encodeURIComponent(filename)}`

// --- Phase 5: restore-failure risk prediction -----------------------------
// There is no training binding here, because there is no training endpoint.
// Training is an operator action run through the ML CLI inside the backend
// container; see docs/ML.md.

export const getMLStatus = () => api<MLStatus>('/ml/status')

export const listModels = () => api<ModelList>('/ml/models')

export const compareModels = () => api<ModelComparison>('/ml/models/compare')

export const getModel = (modelId: string) =>
  api<ModelDetail>(`/ml/models/${encodeURIComponent(modelId)}`)

export const getModelMetrics = (modelId: string) =>
  api<ModelMetrics>(`/ml/models/${encodeURIComponent(modelId)}/metrics`)

/** Explicit, operator-initiated. Refused for a fixture-trained model. */
export const activateModel = (modelId: string) =>
  api<ModelDetail>(`/ml/models/${encodeURIComponent(modelId)}/activate`, {
    method: 'POST',
  })

export const deactivateModel = (modelId: string) =>
  api<ModelDetail>(`/ml/models/${encodeURIComponent(modelId)}/deactivate`, {
    method: 'POST',
  })

export const predictBackup = (backupId: string) =>
  api<Prediction>(`/backups/${encodeURIComponent(backupId)}/predict`, {
    method: 'POST',
  })

export const getBackupPredictions = (backupId: string) =>
  api<BackupPredictions>(`/backups/${encodeURIComponent(backupId)}/predictions`)

export const listPredictions = (params: { applicationId?: string; risk?: string } = {}) => {
  const query = new URLSearchParams()
  if (params.applicationId) query.set('application_id', params.applicationId)
  if (params.risk) query.set('risk', params.risk)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return api<PredictionFeed>(`/ml/predictions${suffix}`)
}

// --- Phase 6: verification scheduling -------------------------------------
// Generating a plan is a preview. Approval reserves its backups; execution
// returns at once and the backend's verification scheduler dispatches one
// verification at a time.

export const getSchedulingStatus = () => api<SchedulingStatus>('/scheduling/status')

export const listVerificationPolicies = () =>
  api<VerificationPolicy[]>('/verification-policies')

export const createVerificationPolicy = (payload: VerificationPolicyCreate) =>
  api<VerificationPolicy>('/verification-policies', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateVerificationPolicy = (policyId: string, payload: VerificationPolicyUpdate) =>
  api<VerificationPolicy>(`/verification-policies/${encodeURIComponent(policyId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })

export const getSchedulingCandidates = (params: { policyId?: string; applicationId?: string } = {}) => {
  const query = new URLSearchParams()
  if (params.policyId) query.set('policy_id', params.policyId)
  if (params.applicationId) query.set('application_id', params.applicationId)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return api<SchedulingCandidates>(`/scheduling/candidates${suffix}`)
}

export const createVerificationPlan = (payload: PlanCreateRequest) =>
  api<VerificationPlanDetail>('/scheduling/plans', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const listVerificationPlans = (status?: string) =>
  api<VerificationPlan[]>(
    `/scheduling/plans${status ? `?status=${encodeURIComponent(status)}` : ''}`,
  )

export const getVerificationPlan = (planId: string) =>
  api<VerificationPlanDetail>(`/scheduling/plans/${encodeURIComponent(planId)}`)

export const getVerificationPlanItems = (planId: string) =>
  api<PlanItemList>(`/scheduling/plans/${encodeURIComponent(planId)}/items`)

export const getVerificationPlanReport = (planId: string) =>
  api<PlanReport>(`/scheduling/plans/${encodeURIComponent(planId)}/report`)

export const approveVerificationPlan = (planId: string) =>
  api<VerificationPlan>(`/scheduling/plans/${encodeURIComponent(planId)}/approve`, {
    method: 'POST',
  })

export const executeVerificationPlan = (planId: string) =>
  api<VerificationPlan>(`/scheduling/plans/${encodeURIComponent(planId)}/execute`, {
    method: 'POST',
  })

export const cancelVerificationPlan = (planId: string) =>
  api<VerificationPlan>(`/scheduling/plans/${encodeURIComponent(planId)}/cancel`, {
    method: 'POST',
    body: JSON.stringify({ reason: 'cancelled from the operations console' }),
  })

export const listSchedulingEvaluations = () =>
  api<SchedulingEvaluations>('/scheduling/evaluations')
