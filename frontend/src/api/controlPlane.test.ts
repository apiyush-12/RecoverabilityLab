// TEST-ONLY: fetch is mocked here to pin the request contract of each API
// binding. Nothing in this file is used by the running application.
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as api from './controlPlane'

const calls: { url: string; method: string; body?: string }[] = []

function mockFetch() {
  calls.length = 0
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? 'GET', body: init?.body as string | undefined })
      return new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }),
  )
}

afterEach(() => vi.unstubAllGlobals())

// Page-to-endpoint contract: every operation the console performs and the
// backend route it must hit.
const CONTRACT: [string, () => Promise<unknown>, string, string][] = [
  ['health', () => api.getHealth(), 'GET', '/api/v1/health'],
  ['system status', () => api.getSystemStatus(), 'GET', '/api/v1/system/status'],
  ['list applications', () => api.listApplications(), 'GET', '/api/v1/applications'],
  ['delete application', () => api.deleteApplication('app'), 'DELETE', '/api/v1/applications/app'],
  ['test connection', () => api.testConnection('app'), 'POST', '/api/v1/applications/app/test-connection'],
  ['create backup', () => api.createBackup('app'), 'POST', '/api/v1/applications/app/backups'],
  ['list backups', () => api.listBackups({ status: 'COMPLETED' }), 'GET', '/api/v1/backups?status=COMPLETED'],
  ['backup manifest', () => api.getBackupManifest('BK-1'), 'GET', '/api/v1/backups/BK-1/manifest'],
  ['backup policy', () => api.putBackupPolicy('app', {} as never), 'PUT', '/api/v1/applications/app/backup-policy'],
  ['verify backup', () => api.verifyBackup('BK-1'), 'POST', '/api/v1/backups/BK-1/verify'],
  ['verification report', () => api.getVerificationReport('VR-1'), 'GET', '/api/v1/verifications/VR-1/report'],
  ['jobs', () => api.listJobs({ state: 'RUNNING' }), 'GET', '/api/v1/jobs?state=RUNNING'],
  ['job logs', () => api.getJob('JOB-1'), 'GET', '/api/v1/jobs/JOB-1'],
  ['ml status', () => api.getMLStatus(), 'GET', '/api/v1/ml/status'],
  ['activate model', () => api.activateModel('ML-1'), 'POST', '/api/v1/ml/models/ML-1/activate'],
  ['predict', () => api.predictBackup('BK-1'), 'POST', '/api/v1/backups/BK-1/predict'],
  ['research status', () => api.getResearchStatus(), 'GET', '/api/v1/research/status'],
  ['datasets', () => api.listDatasets(), 'GET', '/api/v1/research/datasets'],
  ['scheduling status', () => api.getSchedulingStatus(), 'GET', '/api/v1/scheduling/status'],
  ['create policy', () => api.createVerificationPolicy({ name: 'p' }), 'POST', '/api/v1/verification-policies'],
  ['update policy', () => api.updateVerificationPolicy('VPOL-1', {}), 'PATCH', '/api/v1/verification-policies/VPOL-1'],
  ['candidates', () => api.getSchedulingCandidates({ policyId: 'VPOL-1' }), 'GET', '/api/v1/scheduling/candidates?policy_id=VPOL-1'],
  ['create plan', () => api.createVerificationPlan({}), 'POST', '/api/v1/scheduling/plans'],
  ['approve plan', () => api.approveVerificationPlan('VP-1'), 'POST', '/api/v1/scheduling/plans/VP-1/approve'],
  ['execute plan', () => api.executeVerificationPlan('VP-1'), 'POST', '/api/v1/scheduling/plans/VP-1/execute'],
  ['cancel plan', () => api.cancelVerificationPlan('VP-1'), 'POST', '/api/v1/scheduling/plans/VP-1/cancel'],
  ['plan report', () => api.getVerificationPlanReport('VP-1'), 'GET', '/api/v1/scheduling/plans/VP-1/report'],
  ['evaluations', () => api.listSchedulingEvaluations(), 'GET', '/api/v1/scheduling/evaluations'],
]

describe('control plane API contract', () => {
  it.each(CONTRACT)('%s', async (_name, call, method, path) => {
    mockFetch()
    await call()
    expect(calls).toHaveLength(1)
    expect(calls[0].method).toBe(method)
    expect(new URL(calls[0].url).pathname + new URL(calls[0].url).search).toBe(path)
  })

  it('encodes identifiers in paths', async () => {
    mockFetch()
    await api.getVerificationPlan('VP/../x')
    expect(calls[0].url).toContain('VP%2F..%2Fx')
  })

  it('reports an unreachable backend as an ApiError, not a crash', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    await expect(api.getHealth()).rejects.toMatchObject({ name: 'ApiError', status: 0 })
  })
})
