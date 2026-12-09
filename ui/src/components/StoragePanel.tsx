import { useState } from 'react';
import type { ReactNode } from 'react';
import clsx from 'clsx';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  CheckCircle,
  FolderOpen,
  HardDrive,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
  XCircle,
} from 'lucide-react';
import { api } from '../api/client';
import type { StorageCapabilities, StorageConnection, StorageConnectionInput, StorageKind } from '../api/client';
import { inputCls, KIND_INFO } from '../lib/storage';

// ── Shared bits ──────────────────────────────────────────────

export function KindIcon({ kind, className }: { kind: StorageKind; className?: string }) {
  const Icon = KIND_INFO[kind]?.icon ?? FolderOpen;
  const color = {
    volume: 'text-accent-700 dark:text-accent-400',
    host_path: 'text-accent-700 dark:text-accent-400',
    s3: 'text-warning-700 dark:text-warning-400',
    gcs: 'text-success-700 dark:text-success-400',
  }[kind];
  return <Icon className={clsx('w-4 h-4 shrink-0', color, className)} />;
}

export function CheckBadge({ conn }: { conn: StorageConnection }) {
  const { ok, message } = conn.last_check;
  if (ok === null || ok === undefined) return <span className="text-xs text-faint">not tested</span>;
  return ok ? (
    <span className="inline-flex items-center gap-1 text-xs text-success-700 dark:text-success-400" title={message ?? ''}>
      <CheckCircle className="w-3.5 h-3.5" /> OK
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 text-xs text-danger-700 dark:text-danger-400" title={message ?? ''}>
      <XCircle className="w-3.5 h-3.5" /> Failed
    </span>
  );
}

// S3 presets: fill provider / endpoint / region for the common stores.
const S3_PRESETS: { id: string; label: string; provider: string; endpoint: string; region: string; hint?: string }[] = [
  { id: 'aws', label: 'AWS S3', provider: 'AWS', endpoint: '', region: 'us-east-1' },
  { id: 'r2', label: 'Cloudflare R2', provider: 'Cloudflare', endpoint: 'https://<account-id>.r2.cloudflarestorage.com', region: 'auto', hint: 'Replace <account-id> with your Cloudflare account ID.' },
  { id: 'minio', label: 'MinIO', provider: 'Minio', endpoint: 'http://minio:9000', region: 'us-east-1' },
  { id: 'wasabi', label: 'Wasabi', provider: 'Wasabi', endpoint: 'https://s3.us-east-1.wasabisys.com', region: 'us-east-1' },
  { id: 'do', label: 'DigitalOcean Spaces', provider: 'DigitalOcean', endpoint: 'https://nyc3.digitaloceanspaces.com', region: 'nyc3' },
  { id: 'b2', label: 'Backblaze B2', provider: 'Backblaze', endpoint: 'https://s3.us-west-004.backblazeb2.com', region: 'us-west-004' },
  { id: 'other', label: 'Other S3-compatible', provider: 'Other', endpoint: '', region: '' },
];

function Field({ label, help, children }: { label: string; help?: ReactNode; children: ReactNode }) {
  return (
    <label className="block">
      <span className="block text-xs font-medium text-label mb-1">{label}</span>
      {children}
      {help && <span className="block text-[11px] text-faint mt-1">{help}</span>}
    </label>
  );
}

// ── Add / edit form ──────────────────────────────────────────

export function ConnectionForm({
  workspaceId,
  tenantId,
  caps,
  existing,
  onDone,
  onCancel,
}: {
  workspaceId: string;
  tenantId?: string;
  caps?: StorageCapabilities;
  existing?: StorageConnection;
  onDone: (conn: StorageConnection) => void;
  onCancel: () => void;
}) {
  const editing = !!existing;
  const [kind, setKind] = useState<StorageKind | null>(existing?.kind ?? null);
  const [name, setName] = useState(existing?.name ?? '');
  const [description, setDescription] = useState(existing?.description ?? '');
  const [tenantWide, setTenantWide] = useState(false);
  const c = existing?.config ?? {};
  const [path, setPath] = useState(c.path ?? caps?.kinds.host_path.roots?.[0] ?? '');
  const [bucket, setBucket] = useState(c.bucket ?? '');
  const [prefix, setPrefix] = useState(c.prefix ?? '');
  const [preset, setPreset] = useState(() => {
    if (!existing || existing.kind !== 's3') return 'aws';
    return S3_PRESETS.find((p) => p.provider === c.provider)?.id ?? 'other';
  });
  const [provider, setProvider] = useState(c.provider ?? 'AWS');
  const [endpoint, setEndpoint] = useState(c.endpoint ?? '');
  const [region, setRegion] = useState(c.region ?? 'us-east-1');
  const [cacheMode, setCacheMode] = useState(c.cache_mode ?? 'writes');
  const [projectNumber, setProjectNumber] = useState(c.project_number ?? '');
  const [auth, setAuth] = useState<'keys' | 'host'>(existing && !existing.has_credentials ? 'host' : 'keys');
  const [accessKey, setAccessKey] = useState('');
  const [secretKey, setSecretKey] = useState('');
  const [saJson, setSaJson] = useState('');
  const [error, setError] = useState<string | null>(null);

  const isBucket = kind === 's3' || kind === 'gcs';
  const hostRoots = caps?.kinds.host_path.roots ?? [];

  const save = useMutation({
    mutationFn: () => {
      const config: Record<string, string> = {};
      let credentials: Record<string, string> | undefined;
      if (kind === 'host_path') config.path = path.trim();
      if (isBucket) {
        config.bucket = bucket.trim();
        config.prefix = prefix.trim();
        config.cache_mode = cacheMode;
      }
      if (kind === 's3') {
        config.provider = provider;
        config.endpoint = endpoint.trim();
        config.region = region.trim();
        if (auth === 'keys' && (accessKey || secretKey)) {
          credentials = { access_key_id: accessKey.trim(), secret_access_key: secretKey.trim() };
        }
      }
      if (kind === 'gcs') {
        if (projectNumber.trim()) config.project_number = projectNumber.trim();
        if (auth === 'keys' && saJson.trim()) credentials = { service_account_json: saJson.trim() };
      }
      if (isBucket && auth === 'host' && existing?.has_credentials) credentials = {};
      if (editing) {
        return api.updateStorage(existing!.id, { description, config, credentials });
      }
      const body: StorageConnectionInput = { name: name.trim(), kind: kind!, description, config, credentials };
      return tenantWide && tenantId
        ? api.createTenantStorage(tenantId, body)
        : api.createWorkspaceStorage(workspaceId, body);
    },
    onSuccess: (conn) => onDone(conn),
    onError: (e: Error) => setError(e.message),
  });

  function readKeyFile(file: File) {
    file.text().then((t) => {
      setSaJson(t);
      try {
        const email = JSON.parse(t).client_email;
        if (email && !name) setName(String(email).split('@')[0].toLowerCase().replace(/[^a-z0-9-]/g, '-').slice(0, 40));
      } catch {
        setError('That file is not a JSON key file');
      }
    });
  }

  // Step 1: choose a kind
  if (!kind) {
    return (
      <div className="card p-5 space-y-4" data-testid="storage-kind-picker">
        <div className="flex items-center justify-between">
          <h3 className="text-heading font-medium">Add storage</h3>
          <button onClick={onCancel} className="text-sm text-muted hover:underline">Cancel</button>
        </div>
        <div className="grid sm:grid-cols-2 gap-3">
          {(Object.keys(KIND_INFO) as StorageKind[]).map((k) => {
            const available = caps?.kinds[k]?.available ?? true;
            return (
              <button
                key={k}
                disabled={!available}
                onClick={() => {
                  setKind(k);
                  if (!name) setName(k === 'volume' ? 'data' : k === 'host_path' ? 'shared' : '');
                }}
                className="text-left border dark:border-gray-700 rounded-lg p-4 hover:border-accent-400 hover:bg-accent-50/50 dark:hover:bg-accent-900/10 disabled:opacity-50 disabled:hover:border-gray-200 disabled:cursor-not-allowed"
              >
                <div className="flex items-center gap-2 font-medium text-heading">
                  <KindIcon kind={k} /> {KIND_INFO[k].label}
                </div>
                <p className="text-xs text-muted mt-1">{KIND_INFO[k].help}</p>
                {!available && k === 'host_path' && (
                  <p className="text-[11px] text-warning-700 mt-2 dark:text-warning-400">
                    Disabled: set {caps?.host_roots_setting ?? 'STORAGE_HOST_ROOTS'} in the engine’s .env to allow host folders.
                  </p>
                )}
              </button>
            );
          })}
        </div>
      </div>
    );
  }

  const p = S3_PRESETS.find((x) => x.id === preset);

  // Step 2: details
  return (
    <form
      className="card p-5 space-y-4"
      data-testid="storage-form"
      onSubmit={(e) => {
        e.preventDefault();
        setError(null);
        save.mutate();
      }}
    >
      <div className="flex items-center justify-between">
        <h3 className="text-heading font-medium flex items-center gap-2">
          <KindIcon kind={kind} /> {editing ? `Edit ${existing!.name}` : `Add a ${KIND_INFO[kind].label}`}
        </h3>
        <div className="flex gap-3 text-sm">
          {!editing && (
            <button type="button" onClick={() => setKind(null)} className="text-muted hover:underline">
              Back
            </button>
          )}
          <button type="button" onClick={onCancel} className="text-muted hover:underline">Cancel</button>
        </div>
      </div>

      <div className="grid sm:grid-cols-2 gap-4">
        <Field label="Name" help="Lowercase letters, digits and dashes. Apps see it in env var names (STORAGE_<NAME>_…).">
          <input
            className={inputCls}
            value={name}
            disabled={editing}
            onChange={(e) => setName(e.target.value.toLowerCase())}
            placeholder={isBucket ? 'uploads' : 'data'}
            required
            pattern={"[a-z0-9]([a-z0-9\\-]*[a-z0-9])?"}
          />
        </Field>
        <Field label="Description (optional)">
          <input className={inputCls} value={description} onChange={(e) => setDescription(e.target.value)} />
        </Field>
      </div>

      {kind === 'volume' && (
        <p className="text-xs text-muted">
          The volume is created on the first deploy that mounts it. Several sites can share it; give each
          its own <em>sub folder</em> when you mount it to keep their files apart.
        </p>
      )}

      {kind === 'host_path' && (
        <Field
          label="Folder on the engine host"
          help={hostRoots.length ? <>Must be inside: {hostRoots.map((r) => <code key={r} className="mx-0.5">{r}</code>)}</> : undefined}
        >
          <input className={clsx(inputCls, 'font-mono')} value={path} onChange={(e) => setPath(e.target.value)} placeholder="/srv/adhara/shared" required />
        </Field>
      )}

      {kind === 's3' && (
        <>
          <Field label="Provider">
            <div className="flex flex-wrap gap-2">
              {S3_PRESETS.map((x) => (
                <button
                  type="button"
                  key={x.id}
                  onClick={() => {
                    setPreset(x.id);
                    setProvider(x.provider);
                    setEndpoint(x.endpoint);
                    setRegion(x.region);
                  }}
                  className={clsx(
                    'px-3 py-1.5 rounded-full text-xs border',
                    preset === x.id
                      ? 'bg-accent-solid text-on-accent border-accent-solid'
                      : 'dark:border-gray-600 text-body hover:border-accent-400',
                  )}
                >
                  {x.label}
                </button>
              ))}
            </div>
            {p?.hint && <span className="block text-[11px] text-warning-700 mt-1 dark:text-warning-400">{p.hint}</span>}
          </Field>
          <div className="grid sm:grid-cols-3 gap-4">
            <Field label="Bucket">
              <input className={clsx(inputCls, 'font-mono')} value={bucket} onChange={(e) => setBucket(e.target.value)} placeholder="my-bucket" required />
            </Field>
            <Field label="Region">
              <input className={clsx(inputCls, 'font-mono')} value={region} onChange={(e) => setRegion(e.target.value)} placeholder="us-east-1" />
            </Field>
            <Field label="Folder in bucket (optional)" help="Limits the connection to this prefix.">
              <input className={clsx(inputCls, 'font-mono')} value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="apps/prod" />
            </Field>
          </div>
          {preset !== 'aws' && (
            <Field label="Endpoint URL">
              <input className={clsx(inputCls, 'font-mono')} value={endpoint} onChange={(e) => setEndpoint(e.target.value)} placeholder="https://s3.example.com" required={preset !== 'aws'} />
            </Field>
          )}
        </>
      )}

      {kind === 'gcs' && (
        <div className="grid sm:grid-cols-3 gap-4">
          <Field label="Bucket">
            <input className={clsx(inputCls, 'font-mono')} value={bucket} onChange={(e) => setBucket(e.target.value)} placeholder="my-bucket" required />
          </Field>
          <Field label="Folder in bucket (optional)">
            <input className={clsx(inputCls, 'font-mono')} value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="apps/prod" />
          </Field>
          <Field label="Project number (optional)" help="Only needed to create buckets.">
            <input className={clsx(inputCls, 'font-mono')} value={projectNumber} onChange={(e) => setProjectNumber(e.target.value)} />
          </Field>
        </div>
      )}

      {isBucket && (
        <div className="space-y-3 border-t dark:border-gray-700 pt-4">
          <div className="flex flex-wrap gap-4 text-sm">
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="radio" checked={auth === 'keys'} onChange={() => setAuth('keys')} />
              {kind === 's3' ? 'Access keys' : 'Service-account key'}
            </label>
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="radio" checked={auth === 'host'} onChange={() => setAuth('host')} />
              Engine host’s identity {kind === 's3' ? '(IAM role)' : '(workload identity)'}
            </label>
          </div>
          {auth === 'keys' && kind === 's3' && (
            <div className="grid sm:grid-cols-2 gap-4">
              <Field label="Access key ID">
                <input className={clsx(inputCls, 'font-mono')} value={accessKey} onChange={(e) => setAccessKey(e.target.value)} placeholder={existing?.has_credentials ? existing.credentials_hint ?? 'unchanged' : ''} autoComplete="off" required={!existing?.has_credentials} />
              </Field>
              <Field label="Secret access key">
                <input type="password" className={clsx(inputCls, 'font-mono')} value={secretKey} onChange={(e) => setSecretKey(e.target.value)} placeholder={existing?.has_credentials ? '•••••• (unchanged)' : ''} autoComplete="new-password" required={!existing?.has_credentials || !!accessKey} />
              </Field>
            </div>
          )}
          {auth === 'keys' && kind === 'gcs' && (
            <Field
              label="Service-account JSON key"
              help={existing?.has_credentials ? `Current key: ${existing.credentials_hint}. Leave empty to keep it.` : 'Create one under IAM → Service accounts → Keys. It needs Storage Object Admin (or Viewer for read-only) on the bucket.'}
            >
              <div className="space-y-2">
                <input type="file" accept=".json,application/json" onChange={(e) => e.target.files?.[0] && readKeyFile(e.target.files[0])} className="text-xs" />
                <textarea
                  className={clsx(inputCls, 'font-mono text-xs h-24')}
                  value={saJson}
                  onChange={(e) => setSaJson(e.target.value)}
                  placeholder='…or paste it: {"type": "service_account", …}'
                  required={!existing?.has_credentials}
                />
              </div>
            </Field>
          )}
          {auth === 'host' && (
            <p className="text-xs text-muted">
              No keys are stored. Apps and bucket mounts use the credentials of the machine the engine runs on
              {kind === 's3' ? ' (an EC2 instance role, for example).' : ' (the VM’s service account).'}
            </p>
          )}
          <Field label="Cache when mounted as a folder" help="“writes” suits most apps: reads stream from the bucket, writes are buffered and uploaded. “full” caches reads too (best for files read often).">
            <select className={inputCls} value={cacheMode} onChange={(e) => setCacheMode(e.target.value)}>
              {(caps?.cache_modes ?? ['off', 'minimal', 'writes', 'full']).map((m) => (
                <option key={m} value={m}>{m}</option>
              ))}
            </select>
          </Field>
        </div>
      )}

      {!editing && tenantId && (
        <label className="flex items-center gap-2 text-sm cursor-pointer">
          <input type="checkbox" checked={tenantWide} onChange={(e) => setTenantWide(e.target.checked)} />
          Share with every workspace in this tenant
        </label>
      )}

      {error && (
        <p className="text-sm text-danger-700 dark:text-danger-400 flex items-start gap-1.5">
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {error}
        </p>
      )}

      <div className="flex justify-end gap-2">
        <button
          type="submit"
          disabled={save.isPending}
          className="btn-primary flex items-center gap-1.5 px-4 py-2 text-sm"
        >
          {save.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
          {editing ? 'Save' : isBucket ? 'Save and test' : 'Add storage'}
        </button>
      </div>
    </form>
  );
}

// ── Plugin status ────────────────────────────────────────────

export function BucketMountNotice({ caps }: { caps?: StorageCapabilities }) {
  if (!caps || caps.bucket_mounts.enabled) return null;
  return (
    <div className="text-xs rounded-lg border border-warning-200 dark:border-warning-800 bg-warning-50 dark:bg-warning-900/20 text-warning-800 dark:text-warning-300 px-3 py-2">
      Buckets can be given to apps as credentials (env vars). To mount them as folders, install the rclone
      volume plugin on the engine host: <code>make storage-plugin</code> (or <code>{caps.plugin_install}</code>).
    </div>
  );
}

// ── Workspace panel ──────────────────────────────────────────

export function StoragePanel({ workspaceId, tenantId }: { workspaceId: string; tenantId?: string }) {
  const qc = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<StorageConnection | null>(null);
  const { data: caps } = useQuery({ queryKey: ['storage-caps'], queryFn: api.storageCapabilities, staleTime: 60_000 });
  const { data: conns, isLoading } = useQuery({
    queryKey: ['storage', workspaceId],
    queryFn: () => api.listWorkspaceStorage(workspaceId),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ['storage', workspaceId] });
  const check = useMutation({
    mutationFn: (id: string) => api.checkStorage(id),
    onSettled: refresh,
  });

  return (
    <div className="space-y-4" data-testid="storage-panel">
      <div className="flex items-start justify-between gap-4">
        <p className="text-sm text-muted max-w-2xl">
          Storage connections are disks and buckets this workspace’s sites can use. Add one here, then mount it
          on a site from the site’s <strong>Storage</strong> tab, as a folder or as credentials in env vars.
        </p>
        {!adding && (
          <button
            onClick={() => { setAdding(true); setEditing(null); }}
            className="btn-primary flex items-center gap-2 px-4 py-2 text-sm shrink-0"
          >
            <Plus className="w-4 h-4" /> Add storage
          </button>
        )}
      </div>

      <BucketMountNotice caps={caps} />

      {adding && (
        <ConnectionForm
          workspaceId={workspaceId}
          tenantId={tenantId}
          caps={caps}
          onCancel={() => setAdding(false)}
          onDone={() => { setAdding(false); refresh(); }}
        />
      )}

      {isLoading ? (
        <p className="text-muted">Loading…</p>
      ) : !conns?.length ? (
        !adding && (
          <div className="card p-8 text-center text-sm text-muted">
            <HardDrive className="w-8 h-8 mx-auto mb-2 text-faint" />
            No storage yet. Add a volume for app data, or connect an S3 or Google Cloud Storage bucket.
          </div>
        )
      ) : (
        <div className="card overflow-hidden">
          <table className="w-full text-sm">
            <thead className="thead">
              <tr>
                <th className="px-4 py-3 font-medium">Name</th>
                <th className="px-4 py-3 font-medium">Location</th>
                <th className="px-4 py-3 font-medium">Credentials</th>
                <th className="px-4 py-3 font-medium">Used by</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody className="tbody">
              {conns.map((c) =>
                editing === c.id ? (
                  <tr key={c.id}>
                    <td colSpan={6} className="p-3">
                      <ConnectionForm
                        workspaceId={workspaceId}
                        caps={caps}
                        existing={c}
                        onCancel={() => setEditing(null)}
                        onDone={() => { setEditing(null); refresh(); }}
                      />
                    </td>
                  </tr>
                ) : (
                  <tr key={c.id} className="trow" data-testid={`storage-row-${c.name}`}>
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-2 font-medium text-heading">
                        <KindIcon kind={c.kind} /> {c.name}
                      </div>
                      <p className="text-[11px] text-faint">
                        {KIND_INFO[c.kind].short}
                        {c.inherited && ' · shared by tenant'}
                        {c.description && ` · ${c.description}`}
                      </p>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-muted break-all">{c.location}</td>
                    <td className="px-4 py-3 text-xs text-muted">{c.credentials_hint ?? '—'}</td>
                    <td className="px-4 py-3 text-xs">
                      {c.mounts.length ? (
                        <span className="flex flex-wrap gap-1">
                          {c.mounts.map((m) => (
                            <Link key={m.mount_id} to={`/sites/${m.site_id}`} className="link" title={m.mount_path ?? `${m.env_prefix}_* env vars`}>
                              {m.site}
                            </Link>
                          ))}
                        </span>
                      ) : (
                        <span className="text-faint">—</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <CheckBadge conn={c} />
                      {c.last_check.ok === false && (
                        <p className="text-[11px] text-danger-700 dark:text-danger-400 max-w-xs">{c.last_check.message}</p>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex justify-end gap-1">
                        <button
                          title="Test the connection"
                          onClick={() => check.mutate(c.id)}
                          className="p-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-700 text-muted"
                        >
                          {check.isPending && check.variables === c.id
                            ? <Loader2 className="w-4 h-4 animate-spin" />
                            : <RefreshCw className="w-4 h-4" />}
                        </button>
                        {!c.inherited && (
                          <>
                            <button title="Edit" onClick={() => { setEditing(c.id); setAdding(false); }} className="p-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-700 text-muted">
                              <Pencil className="w-4 h-4" />
                            </button>
                            <button title="Remove" onClick={() => setDeleting(c)} className="p-1.5 rounded hover:bg-danger-50 dark:hover:bg-danger-900/20 text-danger-700 dark:text-danger-400">
                              <Trash2 className="w-4 h-4" />
                            </button>
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                ),
              )}
            </tbody>
          </table>
        </div>
      )}

      {deleting && <DeleteDialog conn={deleting} onClose={() => { setDeleting(null); refresh(); }} />}
    </div>
  );
}

function DeleteDialog({ conn, onClose }: { conn: StorageConnection; onClose: () => void }) {
  const [deleteData, setDeleteData] = useState(false);
  const del = useMutation({ mutationFn: () => api.deleteStorage(conn.id, deleteData), onSuccess: onClose });
  const mounted = conn.mounts.length > 0;
  return (
    <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4" onClick={onClose}>
      <div className="card p-5 max-w-md w-full space-y-3" onClick={(e) => e.stopPropagation()}>
        <h3 className="text-heading font-medium">Remove {conn.name}?</h3>
        {mounted ? (
          <p className="text-sm text-warning-700 dark:text-warning-400">
            It is still mounted by {[...new Set(conn.mounts.map((m) => m.site))].join(', ')}. Remove those mounts
            from the sites’ Storage tab first.
          </p>
        ) : conn.kind === 'volume' ? (
          <>
            <p className="text-sm text-muted">The connection is removed. Its Docker volume is kept unless you tick the box.</p>
            <label className="flex items-center gap-2 text-sm text-danger-700 cursor-pointer dark:text-danger-400">
              <input type="checkbox" checked={deleteData} onChange={(e) => setDeleteData(e.target.checked)} />
              Also delete the volume and all its files (can’t be undone)
            </label>
          </>
        ) : (
          <p className="text-sm text-muted">
            Only the connection is removed; the {conn.kind === 'host_path' ? 'folder' : 'bucket'} and its files are not touched.
          </p>
        )}
        {del.error && <p className="text-sm text-danger-700 dark:text-danger-400">{del.error.message}</p>}
        <div className="flex justify-end gap-2">
          <button onClick={onClose} className="px-3 py-2 text-sm text-muted">Cancel</button>
          <button
            disabled={mounted || del.isPending}
            onClick={() => del.mutate()}
            className="btn-danger px-4 py-2 text-sm"
          >
            Remove
          </button>
        </div>
      </div>
    </div>
  );
}
