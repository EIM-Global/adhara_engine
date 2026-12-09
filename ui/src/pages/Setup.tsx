import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import clsx from 'clsx';
import {
  AlertTriangle, Bot, Building2, Check, CheckCircle2, Circle, Copy, ExternalLink, FolderOpen,
  Globe, Loader2, Package, PlayCircle, RefreshCw, Rocket, Server, Trash2,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  APITokenCreateResponse, AppUpsertResponse, DnsCheck, PipelineRun, PlatformConfig, Tenant, TokenPreset,
  Workspace,
} from '../api/client';
import { useEngineInfo } from '../hooks/useEngineInfo';

// ── Helpers ─────────────────────────────────────────────────────────────

const INPUT =
  'w-full border rounded px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 ' +
  'dark:bg-gray-800 dark:border-gray-600 dark:text-gray-200';
const BTN =
  'inline-flex items-center gap-2 bg-blue-600 text-white px-4 py-2 rounded text-sm font-medium ' +
  'hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed';
const BTN_SECONDARY =
  'inline-flex items-center gap-2 border px-3 py-2 rounded text-sm hover:bg-gray-50 ' +
  'dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-800 disabled:opacity-50';

const TEST_SLUG = 'adhara-setup-check';
const TEST_APP = `import os, http.server

PAGE = b"""<!doctype html><title>Adhara Engine</title>
<body style="font-family:system-ui;display:grid;place-items:center;height:90vh">
<div><h1>It works</h1><p>This test app was deployed by the Adhara Engine setup page.</p></div>"""

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass

http.server.HTTPServer(("", int(os.environ["PORT"])), Handler).serve_forever()
`;

const LOCAL_HOSTS = ['localhost', '127.0.0.1', '::1', '[::1]'];
const browserIsLocal =
  LOCAL_HOSTS.includes(window.location.hostname) || window.location.hostname.endsWith('.localhost');
const isIp = (s: string) => /^\d{1,3}(\.\d{1,3}){3}$/.test(s);

function useStored(key: string): [string, (v: string) => void] {
  const [value, setValue] = useState(() => localStorage.getItem(key) ?? '');
  const set = (v: string) => {
    setValue(v);
    if (v) localStorage.setItem(key, v);
    else localStorage.removeItem(key);
  };
  return [value, set];
}

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function CopyBlock({ text, label }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="mb-3">
      {label && <div className="text-xs text-muted mb-1">{label}</div>}
      <div className="relative group">
        <pre className="bg-gray-900 text-gray-100 text-xs rounded p-3 pr-12 overflow-x-auto whitespace-pre-wrap break-all">
          {text}
        </pre>
        <button
          type="button"
          onClick={() => {
            navigator.clipboard.writeText(text);
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          }}
          className="absolute top-2 right-2 p-1.5 rounded bg-gray-700 text-gray-200 hover:bg-gray-600"
          title="Copy"
        >
          {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
        </button>
      </div>
    </div>
  );
}

function Note({ tone = 'info', children }: { tone?: 'info' | 'warn' | 'ok' | 'error'; children: ReactNode }) {
  return (
    <div
      className={clsx(
        'text-sm rounded px-3 py-2 my-3 flex gap-2',
        tone === 'info' && 'bg-blue-50 text-blue-800 dark:bg-blue-950/40 dark:text-blue-200',
        tone === 'warn' && 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200',
        tone === 'ok' && 'bg-green-50 text-green-800 dark:bg-green-950/40 dark:text-green-200',
        tone === 'error' && 'bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300',
      )}
    >
      {tone === 'warn' && <AlertTriangle className="w-4 h-4 mt-0.5 flex-shrink-0" />}
      {tone === 'ok' && <CheckCircle2 className="w-4 h-4 mt-0.5 flex-shrink-0" />}
      <div className="min-w-0">{children}</div>
    </div>
  );
}

function Step({
  n, title, icon: Icon, done, optional, open, onToggle, summary, children,
}: {
  n: number; title: string; icon: typeof Server; done: boolean; optional?: boolean;
  open: boolean; onToggle: () => void; summary?: ReactNode; children: ReactNode;
}) {
  return (
    <section className="card mb-4" data-testid={`setup-step-${n}`}>
      <button type="button" onClick={onToggle} className="w-full flex items-center gap-3 p-4 text-left">
        {done ? (
          <CheckCircle2 className="w-6 h-6 text-green-500 flex-shrink-0" />
        ) : (
          <Circle className="w-6 h-6 text-gray-400 flex-shrink-0" />
        )}
        <Icon className="w-5 h-5 text-blue-600 dark:text-blue-400 flex-shrink-0" />
        <div className="flex-1 min-w-0">
          <div className="text-heading text-base">
            {n}. {title} {optional && <span className="text-xs text-muted font-normal">(optional)</span>}
          </div>
          {!open && summary && <div className="text-xs text-muted truncate mt-0.5">{summary}</div>}
        </div>
      </button>
      {open && <div className="px-4 pb-5 pl-14">{children}</div>}
    </section>
  );
}

// ── Page ────────────────────────────────────────────────────────────────

export default function Setup() {
  const qc = useQueryClient();
  const origin = window.location.origin;

  const [tenantId, setTenantId] = useStored('adhara-setup.tenant');
  const [workspaceId, setWorkspaceId] = useStored('adhara-setup.workspace');
  const [openStep, setOpenStep] = useState<number | null>(null);

  const { data: info } = useEngineInfo();
  const { data: health } = useQuery({ queryKey: ['health'], queryFn: api.health });
  const { data: me } = useQuery({ queryKey: ['me'], queryFn: api.whoami, retry: false });
  const configQ = useQuery({ queryKey: ['platform-config'], queryFn: api.getPlatformConfig, retry: false });
  const { data: tenants, isFetching: tenantsFetching } = useQuery({ queryKey: ['tenants'], queryFn: api.listTenants });
  const { data: workspaces, isFetching: wsFetching } = useQuery({
    queryKey: ['workspaces', tenantId],
    queryFn: () => api.listWorkspaces(tenantId),
    enabled: !!tenantId,
  });
  const { data: tokens } = useQuery({ queryKey: ['api-tokens'], queryFn: api.listTokens });

  const tenant = tenants?.find((t) => t.id === tenantId);
  const workspace = workspaces?.find((w) => w.id === workspaceId);
  const wsPath = tenant && workspace ? `${tenant.slug}/${workspace.slug}` : '';

  // Forget a remembered tenant/workspace that no longer exists.
  useEffect(() => {
    if (tenants && !tenantsFetching && tenantId && !tenant) setTenantId('');
  }, [tenants, tenantsFetching, tenantId, tenant]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (workspaces && !wsFetching && workspaceId && !workspace) setWorkspaceId('');
  }, [workspaces, wsFetching, workspaceId, workspace]); // eslint-disable-line react-hooks/exhaustive-deps

  const [newToken, setNewToken] = useState<APITokenCreateResponse | null>(null);
  const [testOk, setTestOk] = useState(false);

  const config = configQ.data;
  const domainDone = !!config && !(config.platform_domain === 'localhost' && !browserIsLocal);
  const wsTokens = (tokens ?? []).filter(
    (t) => !t.revoked && t.scopes?.some((s) => s.resource_type === 'workspace' && s.resource_id === workspaceId),
  );
  const tokenDone = !!newToken || wsTokens.length > 0;

  const steps = [
    health?.status === 'healthy',
    domainDone,
    !!tenant,
    !!workspace,
    tokenDone,
    false,
    testOk,
  ];
  // Open the first unfinished required step by default.
  const firstTodo = steps.findIndex((d, i) => !d && i !== 5) + 1 || null;
  const current = openStep ?? firstTodo;
  const toggle = (n: number) => setOpenStep(current === n ? 0 : n);
  const allDone = steps.every((d, i) => d || i === 5);

  return (
    <div className="p-6 lg:p-8 max-w-4xl">
      <div className="flex items-center gap-3 mb-2">
        <Rocket className="w-7 h-7 text-blue-600 dark:text-blue-400" />
        <h1 className="text-heading text-2xl">Set up Adhara Engine</h1>
      </div>
      <p className="text-sm text-muted mb-6">
        Get this engine ready to deploy to: where sites are served, who owns them, and an access token for you, your
        scripts or an AI tool such as Claude. Every step can be re-run. The same flow is available from a terminal
        as <code className="text-xs">adhara-engine setup</code>.
      </p>

      {allDone && (
        <Note tone="ok">
          Setup is complete. Deploy something from <Link className="link" to={`/workspaces/${workspaceId}`}>{wsPath}</Link>,
          or ask your AI tool to &ldquo;deploy a small status page to the engine&rdquo;.
        </Note>
      )}

      <Step n={1} title="Engine" icon={Server} done={steps[0]} open={current === 1} onToggle={() => toggle(1)}
        summary={`${origin} · ${info?.name ?? 'Adhara Engine'} ${info?.version ?? ''}`}>
        <dl className="grid grid-cols-[10rem_1fr] gap-y-1 text-sm">
          <dt className="text-label">Engine URL</dt><dd className="text-body font-mono">{origin}</dd>
          <dt className="text-label">Status</dt>
          <dd className={health?.status === 'healthy' ? 'text-green-600' : 'text-red-600'}>{health?.status ?? '…'}</dd>
          <dt className="text-label">Version</dt><dd className="text-body">{info?.version ?? '—'}</dd>
          <dt className="text-label">Signed in as</dt>
          <dd className="text-body">
            {me ? `${me.email || me.name || me.sub}${me.token_name ? ` (token “${me.token_name}”)` : ''}` : '—'}
          </dd>
        </dl>
        {info && !info.token_presets && (
          <Note tone="warn">This engine's API is older than this page; update the engine for every step to work.</Note>
        )}
      </Step>

      <Step n={2} title="Site addresses and domains" icon={Globe} done={steps[1]} open={current === 2}
        onToggle={() => toggle(2)} summary={config ? `Sites at ${config.site_hostname_pattern}` : undefined}>
        {configQ.isError ? (
          <Note tone="warn">
            Only a platform admin can change where sites are served ({errorText(configQ.error)}). Sites are currently at{' '}
            <code>{info?.site_hostname_pattern}</code>.
          </Note>
        ) : config ? (
          <DomainStep config={config} onSaved={() => {
            qc.invalidateQueries({ queryKey: ['platform-config'] });
            qc.invalidateQueries({ queryKey: ['engine-info'] });
          }} />
        ) : (
          <Loader2 className="w-4 h-4 animate-spin" />
        )}
      </Step>

      <Step n={3} title="Tenant (organization)" icon={Building2} done={steps[2]} open={current === 3}
        onToggle={() => toggle(3)} summary={tenant ? `${tenant.name} (${tenant.slug})` : undefined}>
        <PickOrCreate<Tenant>
          kind="tenant"
          items={tenants}
          selectedId={tenantId}
          onSelect={(id) => { setTenantId(id); setWorkspaceId(''); setNewToken(null); setOpenStep(4); }}
          describe={(t) => `${t.slug} · ${t.owner_email}`}
          defaultEmail={me?.email}
          create={(name, slug, email) => api.createTenant({ name, slug: slug || undefined, owner_email: email })}
          onCreated={(t) => {
            qc.setQueryData<Tenant[]>(['tenants'], (old) => [...(old ?? []), t]);
            setTenantId(t.id); setWorkspaceId(''); setOpenStep(4); }}
        />
      </Step>

      <Step n={4} title="Workspace" icon={FolderOpen} done={steps[3]} open={current === 4}
        onToggle={() => toggle(4)} summary={wsPath || undefined}>
        {!tenant ? (
          <p className="text-sm text-muted">Choose a tenant first.</p>
        ) : (
          <>
            <p className="text-sm text-muted mb-3">
              A workspace groups related sites (for example “tools”, “staging”, “production”). Access tokens are
              scoped to one.
            </p>
            <PickOrCreate<Workspace>
              kind="workspace"
              items={workspaces}
              selectedId={workspaceId}
              onSelect={(id) => { setWorkspaceId(id); setNewToken(null); setOpenStep(5); }}
              describe={(w) => `${tenant.slug}/${w.slug}`}
              create={(name, slug) => api.createWorkspace(tenantId, { name, slug: slug || undefined })}
              onCreated={(w) => {
                qc.setQueryData<Workspace[]>(['workspaces', tenantId], (old) => [...(old ?? []), w]);
                setWorkspaceId(w.id); setOpenStep(5); }}
            />
          </>
        )}
      </Step>

      <Step n={5} title="Access for AI tools, scripts and the CLI" icon={Bot} done={steps[4]} open={current === 5}
        onToggle={() => toggle(5)}
        summary={newToken ? `Token “${newToken.name}” created` : wsTokens.length ? `${wsTokens.length} token(s) for ${wsPath}` : undefined}>
        {!workspace || !tenant ? (
          <p className="text-sm text-muted">Choose a workspace first.</p>
        ) : (
          <TokenStep
            wsPath={wsPath}
            workspaceId={workspaceId}
            existing={wsTokens.map((t) => t.name)}
            presets={info?.token_presets}
            newToken={newToken}
            onCreated={(t) => { setNewToken(t); qc.invalidateQueries({ queryKey: ['api-tokens'] }); }}
            sitePattern={info?.site_hostname_pattern ?? ''}
          />
        )}
      </Step>

      <Step n={6} title="Private registry login" icon={Package} done={false} optional open={current === 6}
        onToggle={() => toggle(6)} summary="Pull images from Docker Hub, GHCR, ECR, Artifact Registry…">
        {!workspace ? (
          <p className="text-sm text-muted">Choose a workspace first.</p>
        ) : (
          <RegistryStep workspaceId={workspaceId} wsPath={wsPath} />
        )}
      </Step>

      <Step n={7} title="Test deploy" icon={PlayCircle} done={steps[6]} open={current === 7}
        onToggle={() => toggle(7)} summary={testOk ? 'A test app deployed and answered' : undefined}>
        {!workspace ? (
          <p className="text-sm text-muted">Choose a workspace first.</p>
        ) : (
          <TestStep workspaceId={workspaceId} wsPath={wsPath} onResult={setTestOk} />
        )}
      </Step>
    </div>
  );
}

// ── Step 2: domains ─────────────────────────────────────────────────────

type Mode = 'local' | 'sslip' | 'domain';

function ModeOption({ value, mode, onPick, title, children }: {
  value: Mode; mode: Mode; onPick: (m: Mode) => void; title: string; children: ReactNode;
}) {
  return (
    <label className={clsx(
      'block border rounded p-3 cursor-pointer dark:border-gray-700',
      mode === value && 'border-blue-500 ring-1 ring-blue-500',
    )}>
      <div className="flex items-center gap-2">
        <input type="radio" name="domain-mode" checked={mode === value} onChange={() => onPick(value)} />
        <span className="text-sm font-medium text-heading">{title}</span>
      </div>
      <div className="text-xs text-muted mt-1 ml-5">{children}</div>
    </label>
  );
}

function DomainStep({ config, onSaved }: { config: PlatformConfig; onSaved: () => void }) {
  const initialMode: Mode =
    config.platform_domain === 'localhost' ? (browserIsLocal ? 'local' : 'sslip')
      : config.platform_domain.endsWith('.sslip.io') ? 'sslip' : 'domain';
  const guessIp = config.engine_public_ip || (isIp(window.location.hostname) ? window.location.hostname : '');
  const [mode, setMode] = useState<Mode>(initialMode);
  const [ip, setIp] = useState(guessIp);
  const [domain, setDomain] = useState(initialMode === 'domain' ? config.platform_domain : '');
  const [https, setHttps] = useState(config.sites_https);
  const [dns, setDns] = useState<DnsCheck | null>(null);
  const [applied, setApplied] = useState<number | null>(null);

  const target =
    mode === 'local' ? 'localhost' : mode === 'sslip' ? (ip ? `${ip}.sslip.io` : '') : domain.trim().toLowerCase();
  const useHttps = mode === 'domain' && https;
  const unchanged =
    target === config.platform_domain && useHttps === config.sites_https && (ip || '') === config.engine_public_ip;

  const save = useMutation({
    mutationFn: () => api.updatePlatformConfig({
      platform_domain: target,
      engine_public_ip: ip.trim(),
      sites_https: useHttps,
    }),
    onSuccess: () => { setApplied(null); onSaved(); },
  });
  const check = useMutation({ mutationFn: () => api.dnsCheck(target), onSuccess: setDns });
  const apply = useMutation({ mutationFn: api.applyRouting, onSuccess: (r) => setApplied(r.restarting) });

  const pick = (m: Mode) => { setMode(m); setDns(null); save.reset(); };

  return (
    <div>
      <p className="text-sm text-muted mb-3">
        Every site gets its own address: <code>site.workspace.tenant.&lt;domain&gt;</code>. Pick the domain:
      </p>
      <div className="grid gap-2 mb-4">
        <ModeOption value="local" mode={mode} onPick={pick} title="This computer only (localhost)">
          For a laptop or dev box. <code>*.localhost</code> resolves only on the machine running the engine.
        </ModeOption>
        <ModeOption value="sslip" mode={mode} onPick={pick} title="Server, no domain (IP.sslip.io)">
          Works immediately, no DNS needed: <code>203.0.113.7.sslip.io</code> resolves to 203.0.113.7. HTTP only.
        </ModeOption>
        <ModeOption value="domain" mode={mode} onPick={pick} title="My own domain">
          e.g. <code>apps.example.com</code> → sites at <code>blog.prod.acme.apps.example.com</code>. Needs one wildcard
          DNS record; HTTPS certificates are automatic.
        </ModeOption>
      </div>

      {mode === 'local' && !browserIsLocal && (
        <Note tone="warn">
          You're opening the engine from another computer, so <code>localhost</code> site addresses won't work for you.
          Choose sslip.io or your own domain.
        </Note>
      )}

      <div className="grid sm:grid-cols-2 gap-3 mb-3">
        {mode !== 'local' && (
          <div>
            <label className="block text-sm text-label mb-1" htmlFor="setup-ip">Server public IP</label>
            <input id="setup-ip" className={INPUT} value={ip} onChange={(e) => setIp(e.target.value.trim())}
              placeholder="203.0.113.7" />
          </div>
        )}
        {mode === 'domain' && (
          <div>
            <label className="block text-sm text-label mb-1" htmlFor="setup-domain">Domain</label>
            <input id="setup-domain" className={INPUT} value={domain} onChange={(e) => setDomain(e.target.value)}
              placeholder="apps.example.com" />
          </div>
        )}
      </div>
      {mode === 'domain' && (
        <>
          <label className="flex items-center gap-2 text-sm text-body mb-2">
            <input type="checkbox" checked={https} onChange={(e) => setHttps(e.target.checked)} />
            HTTPS for site addresses (Let's Encrypt; the server's <code>ACME_EMAIL</code> must be set)
          </label>
          {domain && (
            <Note>
              Create this DNS record at your DNS provider:
              <CopyBlock text={`*.${domain.trim().toLowerCase()}    A    ${ip || '<server IP>'}`} />
              It can take a few minutes to propagate. Then use “Check DNS”.
            </Note>
          )}
        </>
      )}

      {target && (
        <p className="text-sm text-body mb-3">
          Example site address:{' '}
          <code>{useHttps ? 'https' : 'http'}://blog.prod.acme.{target}</code>
        </p>
      )}

      <div className="flex flex-wrap gap-2">
        <button type="button" className={BTN} disabled={!target || unchanged || save.isPending}
          onClick={() => save.mutate()}>
          {save.isPending && <Loader2 className="w-4 h-4 animate-spin" />} Save
        </button>
        {mode !== 'local' && (
          <button type="button" className={BTN_SECONDARY} disabled={!target || check.isPending}
            onClick={() => check.mutate()}>
            {check.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />} Check DNS
          </button>
        )}
      </div>

      {save.isError && <Note tone="error">{errorText(save.error)}</Note>}
      {dns && <Note tone={dns.ok ? 'ok' : 'warn'}>{dns.message}</Note>}
      {save.isSuccess && (
        <Note tone="ok">
          Saved. New deploys use <code>{config.site_hostname_pattern}</code>.
          {config.running_sites > 0 && applied === null && (
            <div className="mt-2">
              {config.running_sites} running site(s) still use the old address.{' '}
              <button type="button" className="link" disabled={apply.isPending} onClick={() => apply.mutate()}>
                Restart them with the new address
              </button>
            </div>
          )}
          {applied !== null && <div className="mt-2">Restarting {applied} site(s) in the background.</div>}
        </Note>
      )}
      {(config.sources.platform_domain === 'env') && config.platform_domain !== 'localhost' && (
        <p className="text-xs text-muted mt-2">Currently set by PLATFORM_DOMAIN in the server's .env; saving here overrides it.</p>
      )}
    </div>
  );
}

// ── Steps 3 + 4: pick or create ─────────────────────────────────────────

function PickOrCreate<T extends { id: string; name: string; slug: string }>({
  kind, items, selectedId, onSelect, describe, create, onCreated, defaultEmail,
}: {
  kind: 'tenant' | 'workspace';
  items?: T[];
  selectedId: string;
  onSelect: (id: string) => void;
  describe: (item: T) => string;
  create: (name: string, slug: string, email: string) => Promise<T>;
  onCreated: (item: T) => void;
  defaultEmail?: string;
}) {
  const [showNew, setShowNew] = useState(false);
  const [name, setName] = useState('');
  const [slug, setSlug] = useState('');
  const [email, setEmail] = useState('');
  const mut = useMutation({
    mutationFn: () => create(name.trim(), slug.trim(), (email || defaultEmail || '').trim()),
    onSuccess: (item) => { setShowNew(false); setName(''); setSlug(''); onCreated(item); },
  });
  const creating = showNew || (items && items.length === 0);

  return (
    <div>
      {items && items.length > 0 && (
        <div className="grid sm:grid-cols-2 gap-2 mb-3">
          {items.map((item) => (
            <button key={item.id} type="button" onClick={() => onSelect(item.id)}
              className={clsx(
                'text-left border rounded p-3 dark:border-gray-700 hover:border-blue-400',
                selectedId === item.id && 'border-blue-500 ring-1 ring-blue-500',
              )}>
              <div className="text-sm font-medium text-heading flex items-center gap-2">
                {selectedId === item.id && <Check className="w-4 h-4 text-blue-500" />}
                {item.name}
              </div>
              <div className="text-xs text-muted">{describe(item)}</div>
            </button>
          ))}
        </div>
      )}
      {!creating && (
        <button type="button" className={BTN_SECONDARY} onClick={() => setShowNew(true)}>
          New {kind}
        </button>
      )}
      {creating && (
        <form
          className="grid sm:grid-cols-3 gap-3 items-end"
          onSubmit={(e) => { e.preventDefault(); mut.mutate(); }}
        >
          <div>
            <label className="block text-sm text-label mb-1">{kind === 'tenant' ? 'Organization name' : 'Workspace name'}</label>
            <input className={INPUT} value={name} onChange={(e) => setName(e.target.value)} required
              placeholder={kind === 'tenant' ? 'Acme Labs' : 'Tools'} aria-label={`${kind} name`} />
          </div>
          <div>
            <label className="block text-sm text-label mb-1">Short name (optional)</label>
            <input className={INPUT} value={slug} onChange={(e) => setSlug(e.target.value.toLowerCase())}
              placeholder={kind === 'tenant' ? 'acme' : 'tools'} pattern="[a-z0-9][a-z0-9\-]*[a-z0-9]"
              title="lowercase letters, digits and hyphens" aria-label={`${kind} slug`} />
          </div>
          {kind === 'tenant' ? (
            <div>
              <label className="block text-sm text-label mb-1">Owner email</label>
              <input className={INPUT} type="email" required value={email || defaultEmail || ''}
                onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" aria-label="owner email" />
            </div>
          ) : <div />}
          <div className="sm:col-span-3 flex gap-2">
            <button type="submit" className={BTN} disabled={!name.trim() || mut.isPending}>
              {mut.isPending && <Loader2 className="w-4 h-4 animate-spin" />} Create {kind}
            </button>
            {items && items.length > 0 && (
              <button type="button" className={BTN_SECONDARY} onClick={() => setShowNew(false)}>Cancel</button>
            )}
          </div>
          {mut.isError && <div className="sm:col-span-3"><Note tone="error">{errorText(mut.error)}</Note></div>}
        </form>
      )}
    </div>
  );
}

// ── Step 5: token + connect instructions ───────────────────────────────

const FALLBACK_PRESETS: Record<string, TokenPreset> = {
  agent: {
    description: 'For AI tools: deploy, restart, roll back, env vars, exec, run programs',
    permissions: ['workspace:view', 'workspace:run_jobs', 'site:view', 'site:logs', 'site:create', 'site:update',
      'site:deploy', 'site:restart', 'site:stop', 'site:rollback', 'site:env', 'site:exec'],
  },
};

function TokenStep({
  wsPath, workspaceId, existing, presets, newToken, onCreated, sitePattern,
}: {
  wsPath: string; workspaceId: string; existing: string[];
  presets?: Record<string, TokenPreset>;
  newToken: APITokenCreateResponse | null;
  onCreated: (t: APITokenCreateResponse) => void;
  sitePattern: string;
}) {
  const all: Record<string, TokenPreset> = presets ?? FALLBACK_PRESETS;
  const [name, setName] = useState(`ai-${wsPath.replace('/', '-')}`);
  const [preset, setPreset] = useState('agent' in all ? 'agent' : Object.keys(all)[0]);
  const [registry, setRegistry] = useState(false);
  const [days, setDays] = useState('');
  const mut = useMutation({
    mutationFn: () => {
      const perms = new Set<string>(all[preset].permissions);
      if (registry) perms.add('workspace:update');
      return api.createToken({
        name: name.trim(),
        scopes: [{ resource_type: 'workspace', resource_id: workspaceId, permissions: [...perms].sort() }],
        ...(days ? { expires_at: new Date(Date.now() + Number(days) * 86400_000).toISOString() } : {}),
      });
    },
    onSuccess: onCreated,
  });

  return (
    <div>
      <p className="text-sm text-muted mb-3">
        Creates a token that can only touch <code>{wsPath}</code>, never other workspaces or engine settings.
        Give it to Claude, another AI tool, a CI job or your terminal.
      </p>
      {existing.length > 0 && !newToken && (
        <Note>Tokens already scoped to this workspace: {existing.join(', ')}. You can create another one.</Note>
      )}
      {!newToken && (
        <form className="grid sm:grid-cols-2 gap-3" onSubmit={(e) => { e.preventDefault(); mut.mutate(); }}>
          <div>
            <label className="block text-sm text-label mb-1">Token name</label>
            <input className={INPUT} value={name} onChange={(e) => setName(e.target.value)} required aria-label="token name" />
          </div>
          <div>
            <label className="block text-sm text-label mb-1">Expires</label>
            <select className={INPUT} value={days} onChange={(e) => setDays(e.target.value)} aria-label="expires">
              <option value="">Never</option>
              <option value="30">In 30 days</option>
              <option value="90">In 90 days</option>
              <option value="365">In a year</option>
            </select>
          </div>
          <div className="sm:col-span-2">
            <label className="block text-sm text-label mb-1">What it may do</label>
            <div className="grid gap-1">
              {Object.entries(all).map(([key, p]) => (
                <label key={key} className="flex items-start gap-2 text-sm text-body">
                  <input type="radio" name="preset" className="mt-1" checked={preset === key} onChange={() => setPreset(key)} />
                  <span><span className="font-medium">{key}</span> — {p.description}</span>
                </label>
              ))}
            </div>
            <label className="flex items-start gap-2 text-sm text-body mt-2">
              <input type="checkbox" className="mt-1" checked={registry} onChange={(e) => setRegistry(e.target.checked)} />
              <span>Also allow it to save private registry logins (adds <code>workspace:update</code>)</span>
            </label>
          </div>
          <div className="sm:col-span-2">
            <button type="submit" className={BTN} disabled={!name.trim() || mut.isPending}>
              {mut.isPending && <Loader2 className="w-4 h-4 animate-spin" />} Create token
            </button>
          </div>
          {mut.isError && <div className="sm:col-span-2"><Note tone="error">{errorText(mut.error)}</Note></div>}
        </form>
      )}
      {newToken && <ConnectInstructions token={newToken.token} wsPath={wsPath} sitePattern={sitePattern} />}
    </div>
  );
}

function ConnectInstructions({ token, wsPath, sitePattern }: { token: string; wsPath: string; sitePattern: string }) {
  const origin = window.location.origin;
  const [tab, setTab] = useState<'claude' | 'mcp' | 'cli' | 'rest' | 'prompt'>('claude');
  const mcpJson = JSON.stringify({
    mcpServers: {
      'adhara-engine': {
        command: 'adhara-engine',
        args: ['mcp'],
        env: { ADHARA_ENGINE_URL: origin, ADHARA_ENGINE_TOKEN: token, ADHARA_ENGINE_WORKSPACE: wsPath },
      },
    },
  }, null, 2);
  const tabs = [
    ['claude', 'Claude Code'], ['mcp', 'Other MCP clients'], ['cli', 'Terminal / CI'], ['rest', 'REST API'],
    ['prompt', 'Tell your AI'],
  ] as const;

  return (
    <div>
      <Note tone="warn">Copy this token now — it is shown only once. Anyone with it can deploy to {wsPath}.</Note>
      <CopyBlock text={token} label="Token" />
      <div className="tab-bar flex gap-1 mb-3 border-b dark:border-gray-700">
        {tabs.map(([key, label]) => (
          <button key={key} type="button" onClick={() => setTab(key)}
            className={clsx('px-3 py-1.5 text-sm -mb-px border-b-2',
              tab === key ? 'border-blue-500 text-heading' : 'border-transparent text-muted hover:text-body')}>
            {label}
          </button>
        ))}
      </div>
      {tab === 'claude' && (
        <>
          <p className="text-sm text-muted mb-2">
            On the computer where you use Claude Code, from a clone of the <code>adhara_engine</code> repository:
          </p>
          <CopyBlock label="1. Install the CLI (includes the MCP server)"
            text={'pip install ./cli        # or: uv tool install --from ./cli adhara-engine-cli'} />
          <CopyBlock label="2. Connect, set the default workspace, install the Claude skills and MCP server"
            text={`adhara-engine login --url ${origin} --token ${token} --workspace ${wsPath} --claude`} />
          <p className="text-xs text-muted">Restart Claude Code (or run <code>/mcp</code>) to load the tools, then ask it to deploy something.</p>
        </>
      )}
      {tab === 'mcp' && (
        <>
          <p className="text-sm text-muted mb-2">
            Claude Desktop, Cursor, VS Code and other MCP clients: install the CLI as above, then add this server to the
            client's MCP config:
          </p>
          <CopyBlock text={mcpJson} />
          <CopyBlock label="Or register it with Claude Code directly"
            text={`claude mcp add adhara-engine -e ADHARA_ENGINE_URL=${origin} -e ADHARA_ENGINE_TOKEN=${token} -e ADHARA_ENGINE_WORKSPACE=${wsPath} -- adhara-engine mcp`} />
        </>
      )}
      {tab === 'cli' && (
        <>
          <CopyBlock label="Environment variables (CI, scripts)"
            text={`export ADHARA_ENGINE_URL=${origin}\nexport ADHARA_ENGINE_TOKEN=${token}\nexport ADHARA_ENGINE_WORKSPACE=${wsPath}`} />
          <CopyBlock label="Deploy a directory as an app"
            text={`adhara-engine app up ${wsPath} hello ./hello -r python`} />
        </>
      )}
      {tab === 'rest' && (
        <>
          <CopyBlock label="Check the token"
            text={`curl -H "Authorization: Bearer ${token}" ${origin}/api/v1/me`} />
          <p className="text-xs text-muted">
            Full reference: <a className="link" href={`${origin}/docs`} target="_blank" rel="noreferrer">{origin}/docs</a> and
            AGENT_GUIDE.md in the repository.
          </p>
        </>
      )}
      {tab === 'prompt' && (
        <CopyBlock label="Paste into your AI chat (with the MCP server connected)"
          text={`You can deploy to my Adhara Engine at ${origin} with the adhara-engine MCP tools. ` +
            `Use workspace ${wsPath}. Sites are served at ${sitePattern}. Start with engine_overview, ` +
            `confirm before deleting or stopping anything, and give me the URL after each deploy.`} />
      )}
    </div>
  );
}

// ── Step 6: registry login ──────────────────────────────────────────────

function RegistryStep({ workspaceId, wsPath }: { workspaceId: string; wsPath: string }) {
  const qc = useQueryClient();
  const { data: creds } = useQuery({
    queryKey: ['registry-creds', workspaceId],
    queryFn: () => api.listRegistryCredentials(workspaceId),
  });
  const [registry, setRegistry] = useState('ghcr.io');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [verify, setVerify] = useState(true);
  const save = useMutation({
    mutationFn: () => api.setRegistryCredential(workspaceId, {
      registry: registry.trim(), username: username.trim(), password, verify,
    }),
    onSuccess: () => { setPassword(''); qc.invalidateQueries({ queryKey: ['registry-creds', workspaceId] }); },
  });
  const remove = useMutation({
    mutationFn: (r: string) => api.deleteRegistryCredential(workspaceId, r),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['registry-creds', workspaceId] }),
  });

  return (
    <div>
      <p className="text-sm text-muted mb-3">
        Only needed to run images from a private registry. Public images (Docker Hub, public GHCR) need nothing. Use a
        read-only pull token. The password is encrypted and never shown again.
      </p>
      {creds && creds.length > 0 && (
        <ul className="mb-3 text-sm">
          {creds.map((c) => (
            <li key={c.id} className="flex items-center gap-2 py-1">
              <Check className="w-4 h-4 text-green-500" />
              <span className="font-mono">{c.registry}</span>
              <span className="text-muted">as {c.username} ({c.scope === 'tenant' ? 'all workspaces' : wsPath})</span>
              {c.scope === 'workspace' && (
                <button type="button" className="text-red-500 hover:text-red-700" title="Remove"
                  onClick={() => remove.mutate(c.registry)}>
                  <Trash2 className="w-4 h-4" />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      <form className="grid sm:grid-cols-3 gap-3 items-end" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <div>
          <label className="block text-sm text-label mb-1">Registry</label>
          <input className={INPUT} value={registry} onChange={(e) => setRegistry(e.target.value)} required
            placeholder="ghcr.io" aria-label="registry" />
        </div>
        <div>
          <label className="block text-sm text-label mb-1">Username</label>
          <input className={INPUT} value={username} onChange={(e) => setUsername(e.target.value)} required aria-label="registry username" />
        </div>
        <div>
          <label className="block text-sm text-label mb-1">Password / token</label>
          <input className={INPUT} type="password" autoComplete="new-password" value={password}
            onChange={(e) => setPassword(e.target.value)} required aria-label="registry password" />
        </div>
        <div className="sm:col-span-3 flex flex-wrap items-center gap-4">
          <button type="submit" className={BTN} disabled={save.isPending}>
            {save.isPending && <Loader2 className="w-4 h-4 animate-spin" />} {verify ? 'Verify and save' : 'Save'}
          </button>
          <label className="flex items-center gap-2 text-sm text-body">
            <input type="checkbox" checked={verify} onChange={(e) => setVerify(e.target.checked)} />
            Log in to the registry first to check the credentials
          </label>
        </div>
      </form>
      {save.isError && (
        <Note tone="error">
          {errorText(save.error).replace(/\s*\(send verify=false to store anyway\)/, '')}
          {verify && <div className="text-xs mt-1">If the engine can't reach the registry right now, untick the check and save anyway.</div>}
        </Note>
      )}
      {save.isSuccess && <Note tone="ok">Saved. Sites in {wsPath} can now pull from {save.data.registry}.</Note>}
    </div>
  );
}

// ── Step 7: test deploy ─────────────────────────────────────────────────

const TERMINAL = ['succeeded', 'failed', 'cancelled'];

function TestStep({ workspaceId, wsPath, onResult }: {
  workspaceId: string; wsPath: string; onResult: (ok: boolean) => void;
}) {
  const qc = useQueryClient();
  const [deploy, setDeploy] = useState<AppUpsertResponse | null>(null);
  const [removed, setRemoved] = useState(false);
  const start = useMutation({
    mutationFn: () => api.upsertApp(workspaceId, TEST_SLUG, {
      name: 'Setup check', files: [{ path: 'main.py', content: TEST_APP }], runtime: 'python', container_port: 8080,
    }),
    onSuccess: (r) => { setDeploy(r); setRemoved(false); onResult(false); },
  });
  const runId = deploy?.pipeline_run_id;
  const { data: run } = useQuery<PipelineRun>({
    queryKey: ['setup-pipeline', runId],
    queryFn: () => api.getPipeline(runId!),
    enabled: !!runId,
    refetchInterval: (q) => (q.state.data && TERMINAL.includes(q.state.data.status) ? false : 2000),
  });
  const { data: site } = useQuery({
    queryKey: ['setup-site', deploy?.site_id, run?.status],
    queryFn: () => api.getSite(deploy!.site_id),
    enabled: run?.status === 'succeeded',
  });
  useEffect(() => {
    if (run?.status === 'succeeded') onResult(true);
  }, [run?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const remove = useMutation({
    mutationFn: () => api.deleteSite(deploy!.site_id),
    onSuccess: () => { setRemoved(true); qc.invalidateQueries({ queryKey: ['all-sites'] }); },
  });

  const busy = start.isPending || (!!run && !TERMINAL.includes(run.status)) || (!!runId && !run);
  const hostPort = site?.host_port ?? deploy?.host_port;

  return (
    <div>
      <p className="text-sm text-muted mb-3">
        Builds and runs a tiny Python web app as <code>{wsPath}/{TEST_SLUG}</code> to prove builds, deploys and routing
        work. Remove it afterwards.
      </p>
      <button type="button" className={BTN} disabled={busy} onClick={() => start.mutate()}>
        {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <PlayCircle className="w-4 h-4" />}
        {deploy ? 'Deploy again' : 'Deploy test app'}
      </button>
      {start.isError && <Note tone="error">{errorText(start.error)}</Note>}
      {run && (
        <ol className="mt-4 space-y-1 text-sm" data-testid="setup-stages">
          {run.stages.slice().sort((a, b) => a.order - b.order).map((st) => (
            <li key={st.id} className="flex items-center gap-2">
              {st.status === 'passed' || st.status === 'succeeded' ? <CheckCircle2 className="w-4 h-4 text-green-500" />
                : st.status === 'running' ? <Loader2 className="w-4 h-4 animate-spin text-blue-500" />
                : st.status === 'failed' ? <AlertTriangle className="w-4 h-4 text-red-500" />
                : <Circle className="w-4 h-4 text-gray-400" />}
              <span className="text-body">{st.name}</span>
              <span className="text-xs text-muted">{st.status}</span>
              {st.error && <span className="text-xs text-red-500 truncate">{st.error}</span>}
            </li>
          ))}
        </ol>
      )}
      {run?.status === 'succeeded' && !removed && (
        <Note tone="ok">
          Deployed. Open it:
          <div className="flex flex-col gap-1 mt-1">
            {deploy?.url && (
              <a className="link inline-flex items-center gap-1" href={deploy.url} target="_blank" rel="noreferrer">
                {deploy.url} <ExternalLink className="w-3 h-3" />
              </a>
            )}
            {hostPort && (
              <a className="link inline-flex items-center gap-1" href={`http://${window.location.hostname}:${hostPort}`}
                target="_blank" rel="noreferrer">
                http://{window.location.hostname}:{hostPort} (direct port) <ExternalLink className="w-3 h-3" />
              </a>
            )}
          </div>
          <div className="text-xs mt-2">If the first link doesn't open, re-check step 2 (DNS); the direct port works meanwhile.</div>
          <button type="button" className={clsx(BTN_SECONDARY, 'mt-3')} disabled={remove.isPending} onClick={() => remove.mutate()}>
            <Trash2 className="w-4 h-4" /> Remove test app
          </button>
        </Note>
      )}
      {removed && <Note>Test app removed.</Note>}
      {run && ['failed', 'cancelled'].includes(run.status) && (
        <Note tone="error">
          The pipeline {run.status}. Open the <Link className="link" to={`/sites/${deploy?.site_id}`}>site page</Link> for
          the full logs.
        </Note>
      )}
    </div>
  );
}
