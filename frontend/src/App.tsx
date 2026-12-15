import { lazy, Suspense, type ComponentType } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { AppShell } from './components/layout/AppShell'
import { Loading } from './components/States'

// Route-level code splitting: each page loads on first visit.
const page = <T extends Record<string, unknown>>(loader: () => Promise<T>, name: keyof T) =>
  lazy(async () => ({ default: (await loader())[name] as ComponentType }))

const OverviewPage = page(() => import('./pages/OverviewPage'), 'OverviewPage')
const ApplicationsPage = page(() => import('./pages/ApplicationsPage'), 'ApplicationsPage')
const BackupsPage = page(() => import('./pages/BackupsPage'), 'BackupsPage')
const BackupDetailPage = page(() => import('./pages/BackupDetailPage'), 'BackupDetailPage')
const VerificationsPage = page(() => import('./pages/VerificationsPage'), 'VerificationsPage')
const VerificationDetailPage = page(() => import('./pages/VerificationDetailPage'), 'VerificationDetailPage')
const VerificationSchedulerPage = page(() => import('./pages/VerificationSchedulerPage'), 'VerificationSchedulerPage')
const VerificationPlanDetailPage = page(() => import('./pages/VerificationPlanDetailPage'), 'VerificationPlanDetailPage')
const RiskAnalysisPage = page(() => import('./pages/RiskAnalysisPage'), 'RiskAnalysisPage')
const ModelManagementPage = page(() => import('./pages/ModelManagementPage'), 'ModelManagementPage')
const ResearchPage = page(() => import('./pages/ResearchPage'), 'ResearchPage')
const ResearchEvaluationPage = page(() => import('./pages/ResearchEvaluationPage'), 'ResearchEvaluationPage')
const JobsPage = page(() => import('./pages/JobsPage'), 'JobsPage')
const DemoAppPage = page(() => import('./pages/DemoAppPage'), 'DemoAppPage')

export default function App() {
  return (
    <AppShell>
      <Suspense fallback={<Loading label="Loading page…" />}>
        <Routes>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/applications" element={<ApplicationsPage />} />
          <Route path="/backups" element={<BackupsPage />} />
          <Route path="/backups/:backupId" element={<BackupDetailPage />} />
          <Route path="/verifications" element={<VerificationsPage />} />
          <Route path="/verifications/:verificationId" element={<VerificationDetailPage />} />
          <Route path="/scheduling" element={<VerificationSchedulerPage />} />
          <Route path="/scheduling/plans/:planId" element={<VerificationPlanDetailPage />} />
          <Route path="/risk" element={<RiskAnalysisPage />} />
          <Route path="/models" element={<ModelManagementPage />} />
          <Route path="/research" element={<ResearchPage />} />
          <Route path="/evaluation" element={<ResearchEvaluationPage />} />
          <Route path="/jobs" element={<JobsPage />} />
          <Route path="/demo" element={<DemoAppPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Suspense>
    </AppShell>
  )
}
