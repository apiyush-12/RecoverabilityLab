import {
  Activity,
  Boxes,
  BrainCircuit,
  CalendarClock,
  ChevronsLeft,
  ChevronsRight,
  Database,
  FlaskConical,
  Gauge,
  LayoutDashboard,
  ListChecks,
  Moon,
  ScrollText,
  ShieldCheck,
  Store,
  Sun,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'
import { Link, NavLink, useLocation } from 'react-router-dom'
import { getHealth } from '../../api/controlPlane'
import { CONTROL_PLANE_BASE_URL } from '../../api/client'
import type { ControlPlaneHealth } from '../../api/types'
import { cn } from '../ui/cn'

interface NavItem {
  to: string
  label: string
  icon: LucideIcon
  end?: boolean
}

// Every entry routes to an implemented page. Nothing here is a placeholder.
export const NAV_GROUPS: { label: string; items: NavItem[] }[] = [
  {
    label: 'Workspace',
    items: [
      { to: '/', label: 'Overview', icon: LayoutDashboard, end: true },
      { to: '/applications', label: 'Applications', icon: Boxes },
      { to: '/backups', label: 'Backups', icon: Database },
      { to: '/verifications', label: 'Recovery Verification', icon: ShieldCheck },
      { to: '/scheduling', label: 'Verification Scheduler', icon: CalendarClock },
      { to: '/jobs', label: 'Jobs and Logs', icon: ScrollText },
    ],
  },
  {
    label: 'Intelligence',
    items: [
      { to: '/risk', label: 'AI Risk Analysis', icon: Gauge },
      { to: '/models', label: 'Model Management', icon: BrainCircuit },
      { to: '/research', label: 'Research and Datasets', icon: FlaskConical },
      { to: '/evaluation', label: 'Research Evaluation', icon: ListChecks },
    ],
  },
  {
    label: 'Environment',
    items: [{ to: '/demo', label: 'Demo Company App', icon: Store }],
  },
]

const SEGMENT_LABELS: Record<string, string> = Object.fromEntries(
  NAV_GROUPS.flatMap((g) => g.items).map((item) => [item.to.replace('/', ''), item.label]),
)
SEGMENT_LABELS.plans = 'Plans'

function useTheme(): [string, () => void] {
  const [theme, setTheme] = useState<string>(
    () => window.localStorage.getItem('rlab-theme') ?? 'dark',
  )
  useEffect(() => {
    const root = document.documentElement
    root.classList.remove('dark', 'light')
    root.classList.add(theme)
    window.localStorage.setItem('rlab-theme', theme)
  }, [theme])
  return [theme, () => setTheme((current) => (current === 'dark' ? 'light' : 'dark'))]
}

/** Connection state comes from GET /health, re-checked every 30 seconds. */
function useBackendHealth(): { health: ControlPlaneHealth | null; error: boolean } {
  const [health, setHealth] = useState<ControlPlaneHealth | null>(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    let cancelled = false
    const check = () =>
      getHealth()
        .then((result) => {
          if (!cancelled) {
            setHealth(result)
            setError(false)
          }
        })
        .catch(() => {
          if (!cancelled) {
            setHealth(null)
            setError(true)
          }
        })
    void check()
    const timer = window.setInterval(check, 30_000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [])
  return { health, error }
}

function Breadcrumbs() {
  const { pathname } = useLocation()
  const parts = pathname.split('/').filter(Boolean)
  const crumbs = parts.map((part, index) => ({
    label: SEGMENT_LABELS[part] ?? decodeURIComponent(part),
    to: '/' + parts.slice(0, index + 1).join('/'),
  }))
  return (
    <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-sm">
      <Link to="/" className="text-muted-foreground hover:text-foreground">
        RecoverabilityLab
      </Link>
      {crumbs.length === 0 && (
        <>
          <span className="text-muted-foreground">/</span>
          <span>Overview</span>
        </>
      )}
      {crumbs.map((crumb, index) => (
        <span key={crumb.to} className="flex min-w-0 items-center gap-1.5">
          <span className="text-muted-foreground">/</span>
          {index === crumbs.length - 1 ? (
            <span className="truncate" aria-current="page">{crumb.label}</span>
          ) : (
            <Link to={crumb.to} className="truncate text-muted-foreground hover:text-foreground">
              {crumb.label}
            </Link>
          )}
        </span>
      ))}
    </nav>
  )
}

export function AppShell({ children }: { children: ReactNode }) {
  const [collapsed, setCollapsed] = useState(
    () => window.localStorage.getItem('rlab-sidebar') === 'collapsed',
  )
  const [theme, toggleTheme] = useTheme()
  const { health, error } = useBackendHealth()

  useEffect(() => {
    window.localStorage.setItem('rlab-sidebar', collapsed ? 'collapsed' : 'expanded')
  }, [collapsed])

  const status = error ? 'unreachable' : health ? health.status : 'checking'
  const statusTone =
    status === 'healthy' ? 'bg-ok' : status === 'checking' ? 'bg-muted-foreground' : status === 'degraded' ? 'bg-warn' : 'bg-bad'

  return (
    <div className="flex h-full">
      <aside
        className={cn(
          'flex shrink-0 flex-col border-r border-border bg-surface transition-[width] duration-150',
          collapsed ? 'w-14' : 'w-60',
        )}
      >
        <div className="flex h-12 items-center gap-2 border-b border-border px-3">
          <Activity className="size-5 shrink-0 text-primary" aria-hidden />
          {!collapsed && (
            <div className="min-w-0 leading-tight">
              <div className="truncate text-sm font-semibold">RecoverabilityLab</div>
              <div className="truncate text-[11px] text-muted-foreground">Recovery assurance console</div>
            </div>
          )}
        </div>
        <nav className="flex-1 overflow-y-auto py-2" aria-label="Primary">
          {NAV_GROUPS.map((group) => (
            <div key={group.label} className="mb-2">
              {!collapsed && (
                <div className="px-4 pb-1 pt-2 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                  {group.label}
                </div>
              )}
              <ul className="m-0 list-none p-0">
                {group.items.map((item) => (
                  <li key={item.to}>
                    <NavLink
                      to={item.to}
                      end={item.end}
                      title={collapsed ? item.label : undefined}
                      className={({ isActive }) =>
                        cn(
                          'mx-2 flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm no-underline hover:no-underline',
                          isActive
                            ? 'bg-surface-3 text-foreground'
                            : 'text-muted-foreground hover:bg-surface-2 hover:text-foreground',
                        )
                      }
                    >
                      <item.icon className="size-4 shrink-0" aria-hidden />
                      {!collapsed && <span className="truncate">{item.label}</span>}
                    </NavLink>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>
        <button
          data-ui="collapse"
          type="button"
          onClick={() => setCollapsed((value) => !value)}
          className="flex h-10 items-center gap-2 border-t border-border px-4 text-xs text-muted-foreground hover:text-foreground"
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        >
          {collapsed ? <ChevronsRight className="size-4" /> : <ChevronsLeft className="size-4" />}
          {!collapsed && 'Collapse'}
        </button>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-3 border-b border-border bg-surface px-4">
          <Breadcrumbs />
          <div className="ml-auto flex items-center gap-3 text-xs">
            <span
              className="hidden items-center gap-1.5 rounded-sm border border-border px-2 py-0.5 text-muted-foreground md:inline-flex"
              title="This console manages a local, loopback-only lab. It is not a production deployment."
            >
              Environment: <span className="text-foreground">local lab</span>
            </span>
            <span
              className="inline-flex items-center gap-1.5 text-muted-foreground"
              title={`Control plane at ${CONTROL_PLANE_BASE_URL}`}
              aria-live="polite"
            >
              <span className={cn('size-2 rounded-full', statusTone)} aria-hidden />
              Control plane: <span className="text-foreground">{status}</span>
              {health?.version && <span>· v{health.version}</span>}
            </span>
            <button
              data-ui="theme"
              type="button"
              onClick={toggleTheme}
              className="rounded-md p-1.5 text-muted-foreground hover:bg-surface-3 hover:text-foreground"
              aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            >
              {theme === 'dark' ? <Sun className="size-4" /> : <Moon className="size-4" />}
            </button>
          </div>
        </header>
        <main className="min-w-0 flex-1 overflow-y-auto px-6 py-5">
          <div className="mx-auto max-w-[1440px]">{children}</div>
        </main>
      </div>
    </div>
  )
}
