import { useMemo, useState } from 'react';
import clsx from 'clsx';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ChevronDown, ChevronRight, HardDrive, Loader2, Lock, Plus, RotateCw, Trash2 } from 'lucide-react';
import { api } from '../api/client';
import type { MountMode, SiteMount, StorageConnection } from '../api/client';
import { inputCls, KIND_INFO } from '../lib/storage';
import { BucketMountNotice, CheckBadge, ConnectionForm, KindIcon } from './StoragePanel';

const BUCKET = ['s3', 'gcs'];

function envPrefixFor(name: string) {
  return `STORAGE_${name.toUpperCase().replace(/-/g, '_')}`;
}

// ── Add mount ────────────────────────────────────────────────

function AddMountForm({
  siteId,
  workspaceId,
  tenantId,
  running,
  onDone,
  onCancel,
}: {
  siteId: string;
  workspaceId: string;
  tenantId?: string;
  running: boolean;
  onDone: (m: SiteMount) => void;
  onCancel: () => void;
}) {
  const qc = useQueryClient();
  const { data: caps } = useQuery({ queryKey: ['storage-caps'], queryFn: api.storageCapabilities, staleTime: 60_000 });
  const { data: conns } = useQuery({
    queryKey: ['storage', workspaceId],
    queryFn: () => api.listWorkspaceStorage(workspaceId),
  });
  const [creating, setCreating] = useState(false);
  const [storageId, setStorageId] = useState('');
  const conn: StorageConnection | undefined = conns?.find((c) => c.id === storageId);
  const isBucket = !!conn && BUCKET.includes(conn.kind);
  const mountable = !isBucket || !!caps?.bucket_mounts.enabled;
  const [mode, setMode] = useState<MountMode>('mount');
  const [mountPath, setMountPath] = useState('');
  const [subPath, setSubPath] = useState('');
  const [readOnly, setReadOnly] = useState(false);
  const [envPrefix, setEnvPrefix] = useState('');
  const [standardEnv, setStandardEnv] = useState(true);
  const [restart, setRestart] = useState(running);
  const [error, setError] = useState<string | null>(null);

  function pick(c: StorageConnection) {
    setStorageId(c.id);
    const bucket = BUCKET.includes(c.kind);
    setMode(bucket && !caps?.bucket_mounts.enabled ? 'env' : 'mount');
    setMountPath(`/mnt/${c.name}`);
    setEnvPrefix(envPrefixFor(c.name));
  }

  const add = useMutation({
    mutationFn: () =>
      api.addSiteMount(siteId, {
        storage: storageId,
        mode,
        mount_path: mode === 'mount' ? mountPath.trim() : undefined,
        sub_path: subPath.trim(),
        read_only: readOnly,
        env_prefix: envPrefix.trim() || undefined,
        standard_env: mode === 'env' && standardEnv,
        restart,
      }),
    onSuccess: onDone,
    onError: (e: Error) => setError(e.message),
  });

  if (creating) {
    return (
      <ConnectionForm
        workspaceId={workspaceId}
        tenantId={tenantId}
        caps={caps}
        onCancel={() => setCreating(false)}
        onDone={(c) => {
          qc.invalidateQueries({ queryKey: ['storage', workspaceId] });
          setCreating(false);
          pick(c);
        }}
      />
    );
  }

  const prefix = envPrefix || (conn ? envPrefixFor(conn.name) : 'STORAGE_X');
  const envPreview =
    mode === 'mount'
      ? [`${prefix}_PATH=${mountPath || '/mnt/…'}`]
      : conn?.kind === 's3'
        ? [`${prefix}_BUCKET`, `${prefix}_PREFIX`, `${prefix}_REGION`, `${prefix}_ENDPOINT`, `${prefix}_ACCESS_KEY_ID`, `${prefix}_SECRET_ACCESS_KEY`,
           ...(standardEnv ? ['AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_REGION', 'AWS_DEFAULT_REGION', 'AWS_ENDPOINT_URL_S3'] : [])]
        : [`${prefix}_BUCKET`, `${prefix}_PREFIX`, `${prefix}_CREDENTIALS_FILE`, ...(standardEnv ? ['GOOGLE_APPLICATION_CREDENTIALS'] : [])];

  return (
    <form
      className="card p-5 space-y-4"
      data-testid="mount-form"
      onSubmit={(e) => {
        e.preventDefault();
        setError(null);
        add.mutate();
      }}
    >
      <div className="flex items-center justify-between">
        <h3 className="text-heading font-medium">Add storage to this site</h3>
        <button type="button" onClick={onCancel} className="text-sm text-muted hover:underline">Cancel</button>
      </div>

      <div>
        <span className="block text-xs font-medium text-label mb-2">Storage</span>
        <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-2">
          {conns?.map((c) => (
            <button
              type="button"
              key={c.id}
              onClick={() => pick(c)}
              className={clsx(
                'text-left border rounded-lg px-3 py-2',
                storageId === c.id ? 'border-blue-500 bg-blue-50 dark:bg-blue-900/20' : 'dark:border-gray-700 hover:border-blue-400',
              )}
            >
              <div className="flex items-center gap-2 text-sm font-medium text-heading">
                <KindIcon kind={c.kind} /> {c.name}
                <span className="ml-auto"><CheckBadge conn={c} /></span>
              </div>
              <p className="text-[11px] text-faint font-mono truncate">{c.location}</p>
            </button>
          ))}
          <button
            type="button"
            onClick={() => setCreating(true)}
            className="border border-dashed dark:border-gray-600 rounded-lg px-3 py-2 text-sm text-blue-600 dark:text-blue-400 hover:border-blue-400 flex items-center gap-2"
          >
            <Plus className="w-4 h-4" /> New storage connection
          </button>
        </div>
      </div>

      {conn && (
        <>
          {isBucket && (
            <div className="grid sm:grid-cols-2 gap-2">
              {([
                ['mount', 'As a folder', 'Files appear at a path in the container. Any app can use them; no SDK needed.'],
                ['env', 'As credentials', 'The app gets the bucket name and keys in env vars and uses the S3 / GCS SDK. Fastest for large or many files.'],
              ] as const).map(([m, title, help]) => {
                const disabled = m === 'mount' && !mountable;
                return (
                  <button
                    type="button"
                    key={m}
                    disabled={disabled}
                    onClick={() => setMode(m)}
                    className={clsx(
                      'text-left border rounded-lg px-3 py-2 disabled:opacity-50 disabled:cursor-not-allowed',
                      mode === m ? 'border-blue-500 bg-blue-50 dark:bg-blue-900/20' : 'dark:border-gray-700 hover:border-blue-400',
                    )}
                  >
                    <div className="text-sm font-medium text-heading">{title}</div>
                    <p className="text-[11px] text-muted">{help}</p>
                    {disabled && <p className="text-[11px] text-amber-600 mt-1">Needs the rclone plugin on the engine host (make storage-plugin).</p>}
                  </button>
                );
              })}
            </div>
          )}

          <div className="grid sm:grid-cols-2 gap-4">
            {mode === 'mount' && (
              <label className="block">
                <span className="block text-xs font-medium text-label mb-1">Path in the container</span>
                <input className={clsx(inputCls, 'font-mono')} value={mountPath} onChange={(e) => setMountPath(e.target.value)} placeholder="/app/data" required />
                <span className="block text-[11px] text-faint mt-1">Where the app reads and writes, e.g. /app/uploads.</span>
              </label>
            )}
            <label className="block">
              <span className="block text-xs font-medium text-label mb-1">
                {mode === 'mount' ? 'Sub folder (optional)' : 'Folder in bucket (optional)'}
              </span>
              <input className={clsx(inputCls, 'font-mono')} value={subPath} onChange={(e) => setSubPath(e.target.value)} placeholder="my-site" />
              <span className="block text-[11px] text-faint mt-1">
                Use only this folder of the {KIND_INFO[conn.kind].short.toLowerCase()}, so sites sharing it keep their files apart.
              </span>
            </label>
            <label className="block">
              <span className="block text-xs font-medium text-label mb-1">Env var prefix</span>
              <input className={clsx(inputCls, 'font-mono')} value={envPrefix} onChange={(e) => setEnvPrefix(e.target.value.toUpperCase())} />
            </label>
          </div>

          <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
            {mode === 'mount' && (
              <label className="flex items-center gap-2 cursor-pointer">
                <input type="checkbox" checked={readOnly} onChange={(e) => setReadOnly(e.target.checked)} /> Read-only
              </label>
            )}
            {mode === 'env' && (
              <label className="flex items-center gap-2 cursor-pointer">
                <input type="checkbox" checked={standardEnv} onChange={(e) => setStandardEnv(e.target.checked)} />
                Also set the standard {conn.kind === 's3' ? 'AWS_*' : 'GOOGLE_APPLICATION_CREDENTIALS'} variables (SDKs pick them up automatically)
              </label>
            )}
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={restart} onChange={(e) => setRestart(e.target.checked)} />
              Restart the site now to apply
            </label>
          </div>

          <div className="text-xs text-muted">
            The app will see:{' '}
            {envPreview.map((v) => (
              <code key={v} className="mr-1 px-1 rounded bg-gray-100 dark:bg-gray-800">{v}</code>
            ))}
          </div>
        </>
      )}

      {error && (
        <p className="text-sm text-red-600 dark:text-red-400 flex items-start gap-1.5">
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {error}
        </p>
      )}

      <div className="flex justify-end">
        <button
          type="submit"
          disabled={!conn || add.isPending}
          className="flex items-center gap-1.5 bg-blue-600 text-white px-4 py-2 rounded-lg text-sm hover:bg-blue-700 disabled:opacity-50"
        >
          {add.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
          {add.isPending && restart ? 'Adding and restarting…' : 'Add storage'}
        </button>
      </div>
    </form>
  );
}

// ── Mount list ───────────────────────────────────────────────

export function SiteStoragePanel({
  siteId,
  workspaceId,
  tenantId,
  running,
}: {
  siteId: string;
  workspaceId?: string;
  tenantId?: string;
  running: boolean;
}) {
  const qc = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [pendingRemoval, setPendingRemoval] = useState(false);
  const { data: caps } = useQuery({ queryKey: ['storage-caps'], queryFn: api.storageCapabilities, staleTime: 60_000 });
  const { data: mounts, isLoading } = useQuery({ queryKey: ['mounts', siteId], queryFn: () => api.listSiteMounts(siteId) });

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['mounts', siteId] });
    qc.invalidateQueries({ queryKey: ['storage'] });
    qc.invalidateQueries({ queryKey: ['site', siteId] });
    qc.invalidateQueries({ queryKey: ['site-status', siteId] });
    qc.invalidateQueries({ queryKey: ['releases', siteId] });
  };
  const restartMut = useMutation({
    mutationFn: () => api.restartSite(siteId),
    onSuccess: () => { setPendingRemoval(false); setNotice({ ok: true, text: 'Restarted with the current storage.' }); },
    onError: (e: Error) => setNotice({ ok: false, text: e.message }),
    onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: ({ id, restart }: { id: string; restart: boolean }) => api.removeSiteMount(siteId, id, restart),
    onSuccess: (r) => {
      if (r.restart) setNotice({ ok: r.restart.restarted, text: r.restart.message });
      else setPendingRemoval(true);
    },
    onError: (e: Error) => setNotice({ ok: false, text: e.message }),
    onSettled: refresh,
  });

  const unapplied = useMemo(() => (mounts ?? []).filter((m) => !m.applied), [mounts]);
  const needsRestart = running && (unapplied.length > 0 || pendingRemoval);

  return (
    <div className="space-y-4" data-testid="site-storage">
      <div className="flex items-start justify-between gap-4">
        <p className="text-sm text-muted max-w-2xl">
          Give this site persistent folders and buckets. Mounts are kept across deploys, restarts and rollbacks.
          {workspaceId && (
            <> Manage connections in the <Link to={`/workspaces/${workspaceId}?tab=storage`} className="link">workspace’s Storage tab</Link>.</>
          )}
        </p>
        {!adding && workspaceId && (
          <button
            onClick={() => { setAdding(true); setNotice(null); }}
            className="flex items-center gap-2 bg-blue-600 text-white px-4 py-2 rounded-lg text-sm hover:bg-blue-700 shrink-0"
          >
            <Plus className="w-4 h-4" /> Add storage
          </button>
        )}
      </div>

      <BucketMountNotice caps={caps} />

      {needsRestart && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-blue-200 dark:border-blue-800 bg-blue-50 dark:bg-blue-900/20 px-4 py-2 text-sm text-blue-800 dark:text-blue-300" data-testid="apply-banner">
          <span>Storage changes apply when the site restarts or deploys.</span>
          <button
            onClick={() => restartMut.mutate()}
            disabled={restartMut.isPending}
            className="flex items-center gap-1.5 bg-blue-600 text-white px-3 py-1.5 rounded-lg text-xs hover:bg-blue-700 disabled:opacity-50"
          >
            {restartMut.isPending ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RotateCw className="w-3.5 h-3.5" />}
            Restart now
          </button>
        </div>
      )}

      {notice && (
        <p className={clsx('text-sm', notice.ok ? 'text-green-700 dark:text-green-400' : 'text-red-600 dark:text-red-400')} data-testid="storage-notice">
          {notice.text}
        </p>
      )}

      {adding && workspaceId && (
        <AddMountForm
          siteId={siteId}
          workspaceId={workspaceId}
          tenantId={tenantId}
          running={running}
          onCancel={() => setAdding(false)}
          onDone={(m) => {
            setAdding(false);
            if (m.restart) setNotice({ ok: m.restart.restarted, text: m.restart.message });
            refresh();
          }}
        />
      )}

      {isLoading ? (
        <p className="text-muted">Loading…</p>
      ) : !mounts?.length ? (
        !adding && (
          <div className="card p-8 text-center text-sm text-muted">
            <HardDrive className="w-8 h-8 mx-auto mb-2 text-faint" />
            No storage mounted. Files written inside the container are lost when it is replaced; add a volume
            or bucket to keep them.
          </div>
        )
      ) : (
        <div className="card divide-y dark:divide-gray-700">
          {mounts.map((m) => (
            <div key={m.id} className="px-4 py-3" data-testid={`mount-${m.storage.name}`}>
              <div className="flex items-center gap-3">
                <button onClick={() => setOpen(open === m.id ? null : m.id)} className="text-faint">
                  {open === m.id ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                </button>
                <KindIcon kind={m.storage.kind} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <span className="font-mono text-heading">
                      {m.mode === 'mount' ? m.mount_path : `${m.env_prefix}_*`}
                    </span>
                    <span className="text-faint">←</span>
                    <span className="font-medium">{m.storage.name}</span>
                    {m.sub_path && <span className="text-xs text-muted font-mono">/{m.sub_path}</span>}
                    {m.read_only && (
                      <span className="inline-flex items-center gap-0.5 text-[11px] px-1.5 rounded bg-gray-100 dark:bg-gray-700 text-muted">
                        <Lock className="w-3 h-3" /> read-only
                      </span>
                    )}
                    <span className="text-[11px] px-1.5 rounded bg-gray-100 dark:bg-gray-700 text-muted">
                      {m.mode === 'mount' ? 'folder' : 'env vars'}
                    </span>
                    {!m.applied && running && (
                      <span className="text-[11px] px-1.5 rounded bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-400">
                        not applied yet
                      </span>
                    )}
                  </div>
                  <p className="text-[11px] text-faint font-mono truncate">{m.storage.location}</p>
                </div>
                <button
                  title="Remove from this site (data is kept)"
                  disabled={remove.isPending}
                  onClick={() => {
                    const label = m.mode === 'mount' ? m.mount_path : `${m.env_prefix}_* env vars`;
                    if (confirm(`Remove ${m.storage.name} (${label}) from this site? Its data is kept.${running ? '\n\nThe site restarts to apply this.' : ''}`)) {
                      remove.mutate({ id: m.id, restart: running });
                    }
                  }}
                  className="p-1.5 rounded hover:bg-red-50 dark:hover:bg-red-900/20 text-red-500 disabled:opacity-50"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
              {open === m.id && (
                <div className="mt-2 ml-11 text-xs text-muted space-y-1">
                  <p>Env vars the app gets:</p>
                  <div className="flex flex-wrap gap-1">
                    {m.env_vars.map((v) => (
                      <code key={v} className="px-1 rounded bg-gray-100 dark:bg-gray-800">{v}</code>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
