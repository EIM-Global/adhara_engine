import { useState } from 'react';
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { useAuth } from 'react-oidc-context';
import { useTheme } from './ThemeProvider';
import { OIDC_ENABLED, useTokenAuth } from '../auth/AuthProvider';
import { LayoutDashboard, Building2, Globe, Activity, Boxes, ExternalLink, ChevronRight, Layers, LogOut, User, Key, Settings, Sun, Moon, Package, Rocket } from 'lucide-react';
import clsx from 'clsx';
import { api } from '../api/client';
import { siteUrlFor, useEngineInfo } from '../hooks/useEngineInfo';
import type { SiteSummary } from '../api/client';
import { BrandLockup } from './brand/BrandMark';

const NAV = [
  { to: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { to: '/sites', label: 'Sites', icon: Layers },
  { to: '/services', label: 'Services', icon: Boxes },
  { to: '/registry', label: 'Registry', icon: Package },
  { to: '/tenants', label: 'Tenants', icon: Building2 },
  { to: '/ports', label: 'Ports', icon: Globe },
  { to: '/tokens', label: 'API Tokens', icon: Key },
  { to: '/settings', label: 'Settings', icon: Settings },
  { to: '/setup', label: 'Setup', icon: Rocket },
];

function SiteStatusDot({ status }: { status: string }) {
  const isRunning = status === 'running';
  const isError = status === 'error';
  const isDeploying = status === 'deploying' || status === 'building';

  return (
    <span
      className={clsx(
        'inline-block w-2 h-2 rounded-full flex-shrink-0',
        isRunning && 'bg-success-400 shadow-[0_0_6px] shadow-success-400/60',
        isError && 'bg-danger-400',
        isDeploying && 'bg-warning-400 animate-pulse',
        !isRunning && !isError && !isDeploying && 'bg-gray-500',
      )}
    />
  );
}

function TenantGroup({ tenantSlug, sites }: { tenantSlug: string; sites: SiteSummary[] }) {
  const [open, setOpen] = useState(false);
  const { data: info } = useEngineInfo();
  const siteUrl = (site: SiteSummary) => siteUrlFor(site, info);
  const runningCount = sites.filter(s => s.status === 'running').length;

  return (
    <div className="mb-0.5">
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1.5 w-full px-3 py-1 text-left rounded-md hover:bg-white/5 transition-colors group"
      >
        <ChevronRight
          className={clsx(
            'w-3 h-3 text-chrome-ink-muted transition-transform',
            open && 'rotate-90',
          )}
        />
        <span className="text-xs text-chrome-ink group-hover:text-chrome-ink-strong truncate flex-1" title={tenantSlug}>
          {tenantSlug}
        </span>
        <span className="text-[10px] tabular-nums text-chrome-ink-muted">
          {runningCount}/{sites.length}
        </span>
      </button>
      {open && (
        <div className="ml-2">
          {sites.map(site => (
            <div
              key={site.id}
              className="flex items-center gap-2 px-3 py-1 rounded-md group hover:bg-white/5 transition-colors"
            >
              <SiteStatusDot status={site.status} />
              <Link
                to={`/sites/${site.id}`}
                className="flex-1 text-xs text-chrome-ink group-hover:text-chrome-ink-strong truncate transition-colors"
                title={site.name}
              >
                {site.name}
              </Link>
              {site.status === 'running' && (
                <a
                  href={siteUrl(site)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="opacity-0 group-hover:opacity-100 text-chrome-ink-muted hover:text-accent-300 transition-opacity"
                  title={`Open ${siteUrl(site)}`}
                  onClick={e => e.stopPropagation()}
                >
                  <ExternalLink className="w-3 h-3" />
                </a>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function SidebarSites() {
  const { data: sites } = useQuery({
    queryKey: ['all-sites'],
    queryFn: api.listAllSites,
    refetchInterval: 10000,
  });

  if (!sites || sites.length === 0) return null;

  // Group by tenant
  const grouped: Record<string, SiteSummary[]> = {};
  for (const s of sites) {
    const key = s.tenant_slug;
    if (!grouped[key]) grouped[key] = [];
    grouped[key].push(s);
  }

  return (
    <div className="pb-2">
      <div className="text-[10px] font-semibold text-chrome-ink-muted uppercase tracking-[0.12em] px-3 mb-1.5">
        Sites
      </div>
      {Object.entries(grouped).map(([tenantSlug, tenantSites]) => (
        <TenantGroup key={tenantSlug} tenantSlug={tenantSlug} sites={tenantSites} />
      ))}
    </div>
  );
}

function ThemeToggle() {
  const { theme, toggle } = useTheme();

  return (
    <button
      onClick={toggle}
      className="flex items-center gap-2 w-full px-2 py-1.5 text-xs text-chrome-ink-muted rounded-md
                 hover:bg-white/5 hover:text-chrome-ink-strong transition-colors"
      title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
    >
      {theme === 'dark' ? <Sun className="w-3 h-3" /> : <Moon className="w-3 h-3" />}
      {theme === 'dark' ? 'Light mode' : 'Dark mode'}
    </button>
  );
}

function OidcSidebarUser() {
  const auth = useAuth();
  const name = auth.user?.profile?.name || auth.user?.profile?.email || 'User';
  const email = auth.user?.profile?.email;

  return (
    <div className="p-3 border-t border-chrome-line">
      <div className="flex items-center gap-2 mb-2">
        <div className="w-7 h-7 rounded-full bg-accent-400/10 ring-1 ring-accent-400/40 flex items-center justify-center flex-shrink-0">
          <User className="w-3.5 h-3.5 text-accent-300" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-xs font-medium text-chrome-ink-strong truncate">{name}</div>
          {email && <div className="text-[10px] text-chrome-ink-muted truncate">{email}</div>}
        </div>
      </div>
      <ThemeToggle />
      <button
        onClick={() => auth.signoutRedirect()}
        className="flex items-center gap-2 w-full px-2 py-1.5 text-xs text-chrome-ink-muted rounded-md
                   hover:bg-white/5 hover:text-chrome-ink-strong transition-colors mt-1"
      >
        <LogOut className="w-3 h-3" />
        Sign out
      </button>
      <div className="flex items-center gap-2 mt-2 px-2 text-[10px] text-chrome-ink-muted">
        <Activity className="w-2.5 h-2.5" />
        v0.1.0
      </div>
    </div>
  );
}

function TokenSidebarUser() {
  const { logout } = useTokenAuth();
  const navigate = useNavigate();

  const handleLogout = () => {
    logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className="p-3 border-t border-chrome-line">
      <div className="flex items-center gap-2 mb-2">
        <div className="w-7 h-7 rounded-full bg-accent-400/10 ring-1 ring-accent-400/40 flex items-center justify-center flex-shrink-0">
          <Key className="w-3.5 h-3.5 text-accent-300" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-xs font-medium text-chrome-ink-strong truncate">Token Auth</div>
          <div className="text-[10px] text-chrome-ink-muted truncate">API token session</div>
        </div>
      </div>
      <ThemeToggle />
      <button
        onClick={handleLogout}
        className="flex items-center gap-2 w-full px-2 py-1.5 text-xs text-chrome-ink-muted rounded-md
                   hover:bg-white/5 hover:text-chrome-ink-strong transition-colors mt-1"
      >
        <LogOut className="w-3 h-3" />
        Sign out
      </button>
      <div className="flex items-center gap-2 mt-2 px-2 text-[10px] text-chrome-ink-muted">
        <Activity className="w-2.5 h-2.5" />
        v0.1.0
      </div>
    </div>
  );
}

function SidebarUser() {
  if (OIDC_ENABLED) {
    return <OidcSidebarUser />;
  }
  return <TokenSidebarUser />;
}

export default function Layout() {
  const { pathname } = useLocation();

  return (
    <div className="min-h-screen bg-surface-app flex">
      {/* Sidebar — dark chrome in both themes */}
      <aside className="w-60 bg-chrome text-chrome-ink flex flex-col border-r border-chrome-line sticky top-0 h-screen">
        <div className="h-16 px-4 flex items-center border-b border-chrome-line">
          <Link to="/dashboard" aria-label="Adhara Engine home">
            <BrandLockup />
          </Link>
        </div>
        <nav className="flex-1 px-3 py-3 space-y-0.5 overflow-y-auto">
          {NAV.map(({ to, label, icon: Icon }) => (
            <Link
              key={to}
              to={to}
              className={clsx('nav-item', pathname.startsWith(to) && 'active')}
              aria-current={pathname.startsWith(to) ? 'page' : undefined}
            >
              <Icon className="w-4 h-4" strokeWidth={1.75} />
              {label}
            </Link>
          ))}

          <div className="border-t border-chrome-line !my-3" />

          <SidebarSites />
        </nav>
        <SidebarUser />
      </aside>

      {/* Main content */}
      <main className="flex-1 min-w-0 overflow-auto">
        <Outlet />
      </main>
    </div>
  );
}
