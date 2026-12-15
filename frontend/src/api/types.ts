// TypeScript interfaces mirroring the backend API responses.

export type ServiceStatus = 'healthy' | 'unhealthy' | 'unknown'
export type OverallStatus = 'healthy' | 'degraded' | 'unhealthy'

export type Environment = 'development' | 'staging' | 'production'
export type Criticality = 'low' | 'medium' | 'high' | 'critical'
export type DatabaseType = 'postgresql'
export type StorageType = 's3_compatible'
export type OrderStatus = 'pending' | 'paid' | 'shipped' | 'cancelled'

export interface ControlPlaneHealth {
  status: OverallStatus
  service: string
  version: string
  checked_at: string
  checks: Record<string, ServiceStatus>
}

export interface ServiceDetail {
  status: ServiceStatus
  detail: string
  latency_ms: number | null
}

export interface SystemStatus {
  overall_status: OverallStatus
  checked_at: string
  registered_applications: number
  services: Record<string, ServiceStatus>
  details: Record<string, ServiceDetail>
}

export interface ConnectionSummary {
  ref: string
  label: string
  host?: string | null
  port?: number | null
  database?: string | null
  username?: string | null
  endpoint_url?: string | null
  region?: string | null
  default_bucket?: string | null
}

export interface ConnectionOptions {
  database_connections: ConnectionSummary[]
  storage_connections: ConnectionSummary[]
  health_check_refs: string[]
}

export interface Application {
  application_id: string
  name: string
  description: string | null
  environment: Environment
  criticality: Criticality
  database_type: DatabaseType
  database_connection_ref: string
  storage_type: StorageType
  storage_connection_ref: string
  storage_bucket: string
  health_check_ref: string
  created_at: string
  updated_at: string
  database_connection: ConnectionSummary | null
  storage_connection: ConnectionSummary | null
  health_check_url: string | null
}

export interface ApplicationCreate {
  application_id: string
  name: string
  description?: string | null
  environment: Environment
  criticality: Criticality
  database_type: DatabaseType
  database_connection_ref: string
  storage_type: StorageType
  storage_connection_ref: string
  storage_bucket: string
  health_check_ref: string
}

export type ApplicationUpdate = Partial<Omit<ApplicationCreate, 'application_id'>>

export interface CheckResult {
  name: string
  status: ServiceStatus
  detail: string
  latency_ms: number | null
}

export interface ConnectionTestResult {
  application_id: string
  overall_status: OverallStatus
  checked_at: string
  checks: CheckResult[]
}

// ---- Demo invoice application ----

export interface Customer {
  id: number
  name: string
  email: string
  created_at: string
}

export interface Order {
  id: number
  customer_id: number
  total_amount: string
  status: OrderStatus
  created_at: string
}

export interface Invoice {
  id: number
  order_id: number
  invoice_number: string
  file_key: string
  file_size_bytes: number
  content_type: string
  created_at: string
}

export interface OrderDetail extends Order {
  customer: Customer
  invoice: Invoice | null
}

export interface DemoHealth {
  status: OverallStatus
  service: string
  checks: Record<string, string>
}

// ---- Phase 2: backups, jobs and policies ----

export type BackupStatus = 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED'
export type BackupType = 'FULL'
export type TriggerType = 'MANUAL' | 'SCHEDULED'
// Recovery readiness of a backup. INCONCLUSIVE means the verification
// environment failed, not that the backup is bad.
export type VerificationStatus =
  | 'UNTESTED'
  | 'VERIFYING'
  | 'VERIFIED'
  | 'VERIFICATION_FAILED'
  | 'INCONCLUSIVE'
export type JobState = 'QUEUED' | 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'INTERRUPTED'
export type LogSeverity = 'INFO' | 'WARNING' | 'ERROR'

export interface Backup {
  backup_id: string
  application_id: string
  backup_type: BackupType
  trigger_type: TriggerType
  status: BackupStatus
  verification_status: VerificationStatus
  last_verification_id?: string | null
  last_verification_at?: string | null
  last_verified_at?: string | null
  verification_count?: number
  consistency_mode: string
  backup_method: string

  repository_bucket: string
  repository_prefix: string
  manifest_location: string | null

  database_size_bytes: number | null
  database_sha256: string | null
  object_storage_size_bytes: number | null
  total_size_bytes: number | null
  file_count: number
  warning_count: number

  // null means there was no previous completed backup to compare against
  previous_backup_id: string | null
  size_change_bytes: number | null
  size_change_ratio: number | null
  file_count_change: number | null

  database_type: string
  application_criticality: string
  application_schema_version: string | null
  database_server_version: string | null

  started_at: string | null
  completed_at: string | null
  duration_seconds: number | null
  error_message: string | null
  created_at: string
}

export interface BackupListItem extends Backup {
  application_name: string | null
}

export interface BackupAccepted {
  backup_id: string
  job_id: string
  application_id: string
  status: BackupStatus
  trigger_type: TriggerType
  message: string
}

export interface JobLog {
  id: number
  job_id: string
  backup_id: string | null
  stage: string
  severity: LogSeverity
  message: string
  created_at: string
}

export interface Job {
  job_id: string
  job_type: string
  application_id: string
  backup_id: string | null
  state: JobState
  stage: string
  trigger_type: TriggerType
  created_at: string
  started_at: string | null
  finished_at: string | null
  heartbeat_at: string | null
  error_message: string | null
}

export interface JobDetail extends Job {
  logs: JobLog[]
}

export interface BackupPolicy {
  application_id: string
  enabled: boolean
  schedule_interval_minutes: number
  retention_days: number
  rpo_minutes: number
  rto_minutes: number
  created_at: string
  updated_at: string
  retention_enforced: boolean
}

export interface BackupPolicyUpdate {
  enabled: boolean
  schedule_interval_minutes: number
  retention_days: number
  rpo_minutes: number
  rto_minutes: number
}

export interface BackupManifest {
  backup_id: string
  manifest_location: string
  manifest: Record<string, unknown>
  checksums: Record<string, unknown> | null
}

export interface BackupStatistics {
  total_backups: number
  completed_backups: number
  failed_backups: number
  running_backups: number
  queued_backups: number
  active_jobs: number
  total_backup_size_bytes: number
  latest_backup_at: string | null
  latest_backup_id: string | null
  verified_backups: number
  untested_backups: number
}

// ---- Phase 3: recovery verification ----

export type VerificationRunStatus =
  | 'QUEUED'
  | 'RUNNING'
  | 'PASSED'
  | 'FAILED'
  | 'ERROR'
  | 'INTERRUPTED'
export type CheckStatus = 'PASSED' | 'FAILED' | 'ERROR' | 'SKIPPED'
export type CleanupStatus = 'PENDING' | 'COMPLETED' | 'PARTIAL' | 'FAILED' | 'SKIPPED'

export interface VerificationCheck {
  sequence: number
  check_type: string
  level: number
  name: string
  status: CheckStatus
  expected: string | null
  actual: string | null
  detail: string | null
  items_checked: number | null
  items_failed: number | null
  duration_seconds: number | null
}

export interface VerificationRun {
  verification_id: string
  backup_id: string
  application_id: string
  status: VerificationRunStatus
  stage: string
  trigger_type: 'MANUAL' | 'SCHEDULED'

  failure_category: string | null
  failure_summary: string | null

  // Three separate questions. A backup can be readable and restorable while
  // the application still does not work on the restored data.
  backup_readable: boolean | null
  restore_succeeded: boolean | null
  application_recovered: boolean | null

  checks_total: number
  checks_passed: number
  checks_failed: number
  checks_errored: number
  checks_skipped: number

  rows_restored: number | null
  objects_restored: number | null
  bytes_restored: number | null
  database_restore_seconds: number | null
  object_restore_seconds: number | null
  validation_seconds: number | null
  recovery_time_seconds: number | null

  cleanup_status: CleanupStatus
  cleanup_error: string | null

  queued_at: string
  started_at: string | null
  completed_at: string | null
  duration_seconds: number | null
}

export interface VerificationRunListItem extends VerificationRun {
  application_name: string | null
}

export interface VerificationAccepted {
  verification_id: string
  backup_id: string
  job_id: string
  status: VerificationRunStatus
}

export interface LevelSummary {
  level: number
  name: string
  status: CheckStatus
  checks_total: number
  checks_passed: number
  checks_failed: number
}

export interface VerificationReport {
  run: VerificationRun
  application_name: string | null
  backup_created_at: string | null
  verdict: VerificationRunStatus
  verdict_explanation: string
  infrastructure_failure: boolean
  levels: LevelSummary[]
  checks: VerificationCheck[]
  failed_checks: VerificationCheck[]
}

export interface VerificationStatistics {
  backups_total: number
  backups_by_readiness: Record<string, number>
  runs_by_status: Record<string, number>
  runs_total: number
  verified_share: number | null
  untested_count: number
  average_recovery_time_seconds: number | null
}

export interface RecoveryEnvironment {
  available: boolean
  detail: string
  recovery_database: string | null
  recovery_storage: string | null
  active_runs: number | null
  capacity_available: boolean | null
}

// ---------------------------------------------------------------------------
// Phase 4: research dataset generation
// ---------------------------------------------------------------------------

export type ResearchRunStatus =
  | 'PENDING'
  | 'RUNNING'
  | 'COMPLETED'
  | 'FAILED'
  | 'INTERRUPTED'
  | 'CANCELLED'

export type ResearchScenarioStatus =
  | 'PENDING'
  | 'GENERATING'
  | 'BACKING_UP'
  | 'VERIFYING'
  | 'COMPLETED'
  | 'FAILED'
  | 'SKIPPED'
  | 'INTERRUPTED'

export type DatasetQualityStatus = 'UNKNOWN' | 'OK' | 'WARNING' | 'UNUSABLE'

export interface ResearchStatus {
  research_mode_enabled: boolean
  generation_available: boolean
  reason: string
  max_scenarios_per_run: number
  max_storage_mb: number
  max_duration_minutes: number
  feature_schema_version: string
}

export interface ResearchRun {
  research_run_id: string
  name: string
  config_name: string
  seed: number
  status: ResearchRunStatus
  stage: string | null
  total_scenarios: number
  completed_scenarios: number
  excluded_scenarios: number
  error_count: number
  generated_bytes: number | null
  started_at: string | null
  completed_at: string | null
  duration_seconds: number | null
  created_at: string
  error_message: string | null
  configuration: Record<string, unknown>
  scenarios_by_status: Record<string, number>
  finished_scenarios: number
  progress_ratio: number | null
  estimated_storage_mb: number | null
}

export interface ResearchScenario {
  scenario_id: string
  research_run_id: string
  sequence: number
  workload_group_id: string
  workload_profile: string
  scenario_type: string
  fault_severity: string
  generation_seed: number
  application_id: string | null
  backup_id: string | null
  verification_id: string | null
  expected_outcome: string
  actual_outcome: string | null
  outcome_matched_expectation: boolean | null
  status: ResearchScenarioStatus
  exclusion_reason: string | null
  error_message: string | null
  created_at: string
  started_at: string | null
  completed_at: string | null
  included_in_dataset: boolean
}

export interface DatasetVersion {
  dataset_id: string
  dataset_name: string
  dataset_version: string
  feature_schema_version: string
  source_research_runs: string[]
  row_count: number
  excluded_row_count: number
  healthy_count: number
  failed_count: number
  feature_count: number
  group_count: number
  export_location: string
  checksum: string | null
  split_seed: number | null
  train_count: number | null
  validation_count: number | null
  test_count: number | null
  holdout_count: number | null
  quality_status: DatasetQualityStatus
  created_at: string
  available_files: string[]
}

export interface DatasetQualityReport {
  generated_at?: string
  status?: string
  totals?: Record<string, number | null>
  class_distribution?: Record<string, number>
  failure_category_distribution?: Record<string, number>
  scenario_type_distribution?: Record<string, number>
  workload_profile_distribution?: Record<string, number>
  exclusion_reasons?: Record<string, number>
  missing_values?: Record<string, { missing: number; share: number; nullable_by_design: boolean }>
  splits?: {
    counts?: Record<string, number>
    group_counts?: Record<string, number>
    class_distribution?: Record<string, Record<string, number>>
    seed?: number
    strategy?: string
    usable?: boolean
  }
  leakage?: { passed?: boolean; warnings?: string[] }
  expected_versus_actual_mismatches?: Array<Record<string, unknown>>
  warnings?: string[]
}

export interface DatasetQuality {
  dataset_id: string
  dataset_version: string
  quality_status: DatasetQualityStatus
  report: DatasetQualityReport
}

// --- Phase 5: restore-failure risk prediction -----------------------------
// `failure_probability` is nullable on purpose. When a prediction cannot be
// made the field is null and `status_detail` says why; the UI must show that
// sentence rather than a number.

export type RiskLevel = 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL' | 'UNKNOWN'

export type PredictionStatus =
  | 'AVAILABLE'
  | 'INSUFFICIENT_DATA'
  | 'MODEL_UNAVAILABLE'
  | 'INCOMPATIBLE_SCHEMA'
  | 'ERROR'

export type ModelOrigin = 'RESEARCH' | 'FIXTURE'

export interface RiskThresholds {
  medium: number
  high: number
  critical: number
  /** True while the bands are development defaults, not evidence-based. */
  provisional: boolean
}

export interface HeadlineMetrics {
  partition: string | null
  recall: number | null
  precision: number | null
  average_precision: number | null
  roc_auc: number | null
  brier_score: number | null
}

export interface ModelSummary {
  model_id: string
  model_name: string
  model_type: string
  model_version: string
  origin: ModelOrigin
  status: string
  is_active: boolean
  dataset_version: string | null
  feature_schema_version: string
  schema_compatible: boolean
  /** False for a fixture model or a stale feature schema. */
  activatable: boolean
  training_sample_count: number | null
  positive_sample_count: number | null
  training_group_count: number | null
  calibration_method: string | null
  uncertainty_method: string | null
  headline_metrics: HeadlineMetrics
  created_at: string | null
  activated_at: string | null
}

export interface ModelDetail extends ModelSummary {
  training_configuration: Record<string, unknown>
  software_versions: Record<string, unknown>
  random_seed: number | null
  dataset_checksum: string | null
  validation_sample_count: number | null
  test_sample_count: number | null
  selection_rationale: string | null
  feature_importance: Record<string, unknown>
  artifact_checksum: string | null
  artifact_bytes: number | null
  training_duration_seconds: number | null
  error_message: string | null
  notes: string | null
}

export interface ModelList {
  models: ModelSummary[]
  count: number
}

export interface ModelComparison {
  models: ModelSummary[]
  ranked_by: string
  note: string
}

export interface ImportanceEntry {
  feature: string
  value: number
  method: string
}

export interface ModelMetrics {
  model_id: string
  model_version: string
  origin: ModelOrigin
  validation_metrics: Record<string, unknown>
  test_metrics: Record<string, unknown> | null
  calibration: Record<string, unknown>
  uncertainty: Record<string, unknown>
  feature_importance: {
    global_importance?: ImportanceEntry[]
    permutation_importance?: ImportanceEntry[]
    method_notes?: string[]
    interpretation?: string
  }
  selection_rationale: string | null
  interpretation_note: string
}

export interface MLStatus {
  ml_enabled: boolean
  prediction_available: boolean
  active_model: ModelSummary | null
  registered_model_count: number
  research_model_count: number
  dataset_version_count: number
  prediction_count: number
  feature_schema_version: string
  risk_thresholds: RiskThresholds
  /** Shown verbatim whenever no operational model is available. */
  empty_state_message: string | null
}

export interface RiskIndicator {
  feature: string
  value: unknown
  description: string
  kind: string
}

export interface Prediction {
  prediction_id: string | null
  backup_id: string
  application_id: string | null
  model_id: string | null
  model_version: string | null
  feature_schema_version: string | null
  prediction_status: PredictionStatus
  status_detail: string | null
  failure_probability: number | null
  risk_level: RiskLevel
  uncertainty_score: number | null
  ensemble_mean: number | null
  ensemble_std: number | null
  ambiguity: number | null
  input_quality_flags: string[]
  risk_indicators: RiskIndicator[]
  uncertainty_note: string | null
  inference_duration_ms: number | null
  predicted_at: string | null
}

export interface BackupPredictions {
  backup_id: string
  latest: Prediction | null
  history: Prediction[]
  empty_state_message: string | null
}

export interface PredictionFeed {
  predictions: Prediction[]
  count: number
  risk_distribution: Record<string, number>
  note: string
}

// --- Phase 6: verification scheduling --------------------------------------
// Prediction fields are nullable. A fallback plan has no probabilities at all,
// and the UI must say which strategy actually ranked a plan.

export type SchedulingStrategy =
  | 'RANDOM'
  | 'NEWEST_FIRST'
  | 'PERIODIC'
  | 'RULE_BASED'
  | 'RISK_ONLY'
  | 'UNCERTAINTY_AWARE'

export type FallbackStrategy = 'RULE_BASED' | 'PERIODIC' | 'NEWEST_FIRST' | 'RANDOM'
export type SelectionMethod = 'GREEDY' | 'KNAPSACK'
export type ExecutionMode = 'MANUAL_APPROVAL' | 'AUTOMATIC'

export interface VerificationPolicyFields {
  application_scope?: string[] | null
  scheduling_strategy?: SchedulingStrategy
  fallback_strategy?: FallbackStrategy
  selection_method?: SelectionMethod
  execution_mode?: ExecutionMode
  schedule_interval_minutes?: number
  verification_budget_seconds?: number
  maximum_tests_per_plan?: number
  maximum_candidate_count?: number
  minimum_estimated_test_cost_seconds?: number
  prediction_max_age_minutes?: number
  verified_backup_retest_interval_hours?: number
  failed_backup_retest_interval_hours?: number
  inconclusive_retest_interval_hours?: number
  maximum_deferral_hours?: number
  risk_weight?: number
  uncertainty_weight?: number
  dependency_weight?: number
  urgency_weight?: number
  random_seed?: number
}

export interface VerificationPolicyCreate extends VerificationPolicyFields {
  name: string
  description?: string | null
  enabled?: boolean
}

export interface VerificationPolicyUpdate extends VerificationPolicyFields {
  name?: string
  description?: string | null
  enabled?: boolean
}

export interface VerificationPolicy extends Required<Omit<VerificationPolicyFields, 'application_scope'>> {
  policy_id: string
  name: string
  description: string | null
  enabled: boolean
  application_scope: string[] | null
  weights_normalised: Record<string, number>
  automatic_execution_effective: boolean
  last_scheduled_at: string | null
  created_at: string | null
  updated_at: string | null
}

export interface StrategyDescription {
  strategy: SchedulingStrategy
  requires_model: boolean
  description: string
}

export interface SchedulingStatus {
  verification_scheduler_enabled: boolean
  automatic_execution_allowed: boolean
  model_status: 'AVAILABLE' | 'MODEL_UNAVAILABLE'
  model_id: string | null
  model_version: string | null
  model_unavailable_reason: string | null
  default_eligible_candidate_count: number
  policy_count: number
  enabled_policy_count: number
  plans_by_status: Record<string, number>
  strategies: StrategyDescription[]
  strategy_names: SchedulingStrategy[]
  verification_timeout_seconds: number
  limits: Record<string, number>
}

export interface SchedulingCandidate {
  backup_id: string
  application_id: string
  application_name: string | null
  backup_created_at: string | null
  verification_status: string
  last_verification_at: string | null
  eligible: boolean
  eligibility_reasons: string[]
  exclusion_reasons: string[]
  research: boolean
  criticality_label: string | null
  application_criticality: number | null
  dependency_indicator: number | null
  urgency_score: number | null
  overdue: boolean
  rule_findings: string[]
  estimated_cost_seconds: number | null
  cost_estimation_method: string | null
  cost_sample_count: number | null
  cost_quality_flags: string[]
  prediction_status: string | null
  failure_probability: number | null
  uncertainty_score: number | null
  input_quality_flags: string[]
  prediction_model_version: string | null
  predicted_at: string | null
}

export interface SchedulingCandidates {
  as_of: string
  policy_id: string | null
  eligible_count: number
  excluded_count: number
  out_of_scope_count: number
  incomplete_backup_count: number
  model_available: boolean
  model_version: string | null
  model_unavailable_reason: string | null
  eligible: SchedulingCandidate[]
  excluded: SchedulingCandidate[]
  note: string
}

export type PlanStatus =
  | 'DRAFT'
  | 'APPROVED'
  | 'RUNNING'
  | 'COMPLETED'
  | 'PARTIALLY_COMPLETED'
  | 'FAILED'
  | 'CANCELLED'
  | 'INTERRUPTED'

export interface VerificationPlan {
  plan_id: string
  policy_id: string | null
  trigger_type: string
  requested_strategy: SchedulingStrategy
  actual_strategy: SchedulingStrategy
  /** True only when a model-based strategy actually ranked the plan. */
  ai_assisted: boolean
  fallback_used: boolean
  fallback_reason: string | null
  model_status: string
  model_id: string | null
  model_version: string | null
  feature_schema_version: string | null
  selection_method: SelectionMethod
  random_seed: number | null
  execution_mode: ExecutionMode
  application_scope: string[] | null
  configuration_version: string
  scheduler_version: string
  budget_seconds: number
  maximum_tests: number
  estimated_used_seconds: number
  estimated_remaining_seconds: number
  actual_consumed_seconds: number
  remaining_execution_seconds: number
  budget_overrun_seconds: number
  candidate_count: number
  eligible_count: number
  selected_count: number
  deferred_count: number
  excluded_count: number
  completed_count: number
  passed_count: number
  failed_count: number
  inconclusive_count: number
  skipped_count: number
  status: PlanStatus
  status_detail: string | null
  error_message: string | null
  created_at: string | null
  approved_at: string | null
  started_at: string | null
  completed_at: string | null
  cancelled_at: string | null
}

export interface VerificationPlanDetail extends VerificationPlan {
  configuration_snapshot: Record<string, unknown>
}

export interface PlanCreateRequest {
  policy_id?: string
  application_scope?: string[]
  scheduling_strategy?: SchedulingStrategy
  selection_method?: SelectionMethod
  verification_budget_seconds?: number
  maximum_tests_per_plan?: number
  risk_weight?: number
  uncertainty_weight?: number
  dependency_weight?: number
  urgency_weight?: number
  random_seed?: number
}

export interface ExplanationReason {
  code: string
  text: string
}

export interface PlanItem {
  item_id: number
  plan_id: string
  backup_id: string
  application_id: string
  decision: 'SELECTED' | 'DEFERRED' | 'EXCLUDED'
  selection_rank: number | null
  candidate_rank: number | null
  verification_status_at_planning: string | null
  prediction_status: string | null
  failure_probability: number | null
  uncertainty_score: number | null
  input_quality_flags: string[]
  criticality_label: string | null
  application_criticality: number | null
  dependency_indicator: number | null
  urgency_score: number | null
  overdue: boolean
  rule_findings: string[]
  estimated_cost_seconds: number | null
  cost_estimation_method: string | null
  utility_score: number | null
  priority_score: number | null
  decision_reasons: string[]
  explanation: {
    reasons?: ExplanationReason[]
    disclaimer?: string | null
    model_used?: boolean
  }
  execution_status: string
  reservation_active: boolean
  verification_id: string | null
  verification_outcome: string | null
  actual_cost_seconds: number | null
  execution_detail: string | null
}

export interface PlanItemList {
  plan_id: string
  items: PlanItem[]
  count: number
}

export interface PlanReport {
  plan: VerificationPlan
  budget: Record<string, number | boolean | string | null>
  outcomes: Record<string, number>
  items: Array<Record<string, unknown>>
  deferred_reason_counts: Record<string, number>
  excluded_reason_counts: Record<string, number>
  notes: string[]
}

export interface SchedulingEvaluationEntry {
  evaluation_id: string
  created_at: string | null
  dataset_version: string | null
  split: string | null
  model_id: string | null
  results_are_research_evidence: boolean
  evidence_note: string | null
  summary: Array<{
    strategy: string
    strategy_label?: string
    budget_fraction: number
    recall: number | null
    precision: number | null
    failures_per_hour: number | null
    dispatch_recall?: number | null
    dispatch_overrun_rate?: number | null
  }>
}

export interface SchedulingEvaluations {
  evaluations: SchedulingEvaluationEntry[]
  count: number
  empty_state_message: string | null
}
