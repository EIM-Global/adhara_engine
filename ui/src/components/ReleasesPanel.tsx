import { useEffect, useState } from 'react';
import clsx from 'clsx';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle,
  Loader2,
  Pin,
  RotateCcw,
  Trash2,
  XCircle,
} from 'lucide-react';
import { api } from '../api/client';
import type { EnvChanges, Release, RetentionPolicy, RetentionSiteReport, RollbackChanges } from '../api/client';
import { RetentionPolicyForm } from './RetentionPolicyForm';
import { describePolicy, formatBytes } from '../lib/retention';

// ── Helpers ──────────────────────────────────────────────────

const RELEASE_BADGE: Record<string, string> = {
  live: 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400',
  rolled_back: 'bg-gray-100 text-gray-600 dark:bg-gray-700 dark:text-gray-300',
  failed: 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400',
  deploying: 'bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-400',
  pending: 'bg-yellow-100 text-yellow-700 dark:bg-yellow-900/30 dark:text-yellow-400',
};

const RELEASE_LABEL: Record<string, string> = {
  live: 'live',
  rolled_back: 'previous',
  failed: 'failed',
};

const TRIGGER_LABEL: Record<string, string> = {
  build: 'Build',
  rollback: 'Rollback',
  restart: 'Restart / config change',
  deploy: 'Deploy',
};

function when(iso?: string | null): string {
  if (!iso) return '—';
  return new Date(iso).toLocaleString(undefined, {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

function shortImage(image?: string | null): string {
  if (!image) return '—';
  const at = image.indexOf('@sha256:');
  if (at >= 0) return `${image.slice(0, at).split('/').pop()}@${image.slice(at + 8, at + 20)}`;
  return image.split('/').pop() ?? image;
}

function EnvChips({ changes }: { changes?: EnvChanges | null }) {
  if (!changes) return <span className="text-faint">{'\u2014'}</span>;
  const items = [
    ...changes.added.map((k) => ({ k, sign: '+', cls: 'text-green-700 dark:text-green-400' })),
    ...changes.removed.map((k) => ({ k, sign: '−', cls: 'text-red-700 dark:text-red-400' })),
    ...changes.changed.map((k) => ({ k, sign: '~', cls: 'text-amber-700 dark:text-amber-400' })),
  ];
  if (!items.length) return <span className="text-faint">{'—'}</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {items.map(({ k, sign, cls }) => (
        <code key={sign + k} className={clsx('text-[11px] px-1 rounded bg-gray-100 dark:bg-gray-800', cls)}>
          {sign}{k}
        </code>
      ))}
    </span>
  );
}

// ── Releases list ────────────────────────────────────────────

export function ReleasesPanel({ siteId }: { siteId: string }) {
  const [target, setTarget] = useState<number | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const qc = useQueryClient();
  const { data: releases, isLoading } = useQuery({
    queryKey: ['releases', siteId],
    queryFn: () => api.listReleases(siteId),
    refetchInterval: 15000,
  });
  const pin = useMutation({
    mutationFn: ({ version, pinned }: { version: number; pinned: boolean }) =>
      api.pinRelease(siteId, version, pinned),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['releases', siteId] });
      qc.invalidateQueries({ queryKey: ['retention', siteId] });
    },
    onError: (err) => alert(err.message),
  });

  return (
    <div className="space-y-3">
      <p className="text-xs text-muted">
        Every build, config change and rollback is a release. Rolling back puts that release's image back
        (no rebuild) together with the settings it ran with. New releases are health-checked before they
        replace the running one; if they don't come up, the running release keeps serving.
      </p>
      <CleanupCard siteId={siteId} />
      <div className="card overflow-hidden">
        <table className="w-full text-sm">
          <thead className="thead">
            <tr>
              <th className="px-4 py-3 font-medium">Version</th>
              <th className="px-4 py-3 font-medium">Status</th>
              <th className="px-4 py-3 font-medium">What changed</th>
              <th className="px-4 py-3 font-medium">Image</th>
              <th className="px-4 py-3 font-medium">Env vars</th>
              <th className="px-4 py-3 font-medium">Deployed</th>
              <th className="px-4 py-3 font-medium">Retention</th>
              <th className="px-4 py-3 font-medium" />
            </tr>
          </thead>
          <tbody className="tbody">
            {releases?.map((r: Release) => (
              <ReleaseRow
                key={r.id}
                r={r}
                expanded={expanded === r.id}
                onToggle={() => setExpanded(expanded === r.id ? null : r.id)}
                onRollback={() => setTarget(r.version)}
                onPin={(pinned) => pin.mutate({ version: r.version, pinned })}
              />
            ))}
            {!isLoading && (!releases || releases.length === 0) && (
              <tr>
                <td colSpan={8} className="px-4 py-6 text-center text-faint">No releases yet</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {target !== null && (
        <RollbackDialog siteId={siteId} version={target} onClose={() => setTarget(null)} />
      )}
    </div>
  );
}

function RetentionCell({ r }: { r: Release }) {
  if (r.pruned_at) {
    return <span className="text-faint" title={`Cleaned up ${when(r.pruned_at)}`}>cleaned up</span>;
  }
  const ret = r.retention;
  if (!ret) return <span className="text-faint">{'\u2014'}</span>;
  if (ret.will_clean) {
    return (
      <span className="text-amber-700 dark:text-amber-400" title={ret.reasons.join(', ')}>
        next cleanup
      </span>
    );
  }
  const shown = ret.reasons.filter((x) => x !== 'failed' && x !== 'nothing stored');
  return <span className="text-muted">{shown.length ? `kept: ${shown.join(', ')}` : '\u2014'}</span>;
}

function ReleaseRow({
  r, expanded, onToggle, onRollback, onPin,
}: {
  r: Release; expanded: boolean; onToggle: () => void; onRollback: () => void;
  onPin: (pinned: boolean) => void;
}) {
  const status = r.is_live ? 'live' : r.status;
  const canPin = !r.pruned_at && r.status !== 'failed' && !!r.image;
  return (
    <>
      <tr
        className={clsx('cursor-pointer', r.is_live && 'bg-green-50/50 dark:bg-green-900/10')}
        onClick={onToggle}
        data-testid={`release-v${r.version}`}
      >
        <td className="px-4 py-3 font-mono font-medium">v{r.version}</td>
        <td className="px-4 py-3">
          <span className={clsx('inline-flex px-2 py-0.5 rounded-full text-xs font-medium',
            RELEASE_BADGE[status] ?? 'bg-gray-100 text-gray-600 dark:bg-gray-700 dark:text-gray-300')}>
            {RELEASE_LABEL[status] ?? status}
          </span>
        </td>
        <td className="px-4 py-3 text-xs">
          {TRIGGER_LABEL[r.trigger ?? ''] ?? (r.trigger || '—')}
          {r.restored_from_version != null && (
            <span className="text-muted"> of v{r.restored_from_version}</span>
          )}
        </td>
        <td className="px-4 py-3 font-mono text-xs text-muted whitespace-nowrap" title={r.image ?? ''}>
          {shortImage(r.image)}
          {r.image && r.image_available === 'missing' && (
            <span className="ml-1 text-red-600 dark:text-red-400" title="This image is no longer available">
              (gone)
            </span>
          )}
        </td>
        <td className="px-4 py-3"><EnvChips changes={r.env_changes} /></td>
        <td className="px-4 py-3 text-xs text-muted whitespace-nowrap">
          {when(r.deployed_at ?? r.created_at)}
        </td>
        <td className="px-4 py-3 text-xs"><RetentionCell r={r} /></td>
        <td className="px-4 py-3 text-right whitespace-nowrap">
          {(canPin || r.pinned) && (
            <button
              onClick={(e) => { e.stopPropagation(); onPin(!r.pinned); }}
              title={r.pinned ? 'Unpin: let the cleanup policy decide' : 'Pin: never clean this release up'}
              aria-label={r.pinned ? `Unpin v${r.version}` : `Pin v${r.version}`}
              className={clsx('inline-flex items-center p-1 mr-2 rounded-md align-middle',
                r.pinned ? 'text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-900/20'
                  : 'text-faint hover:text-gray-700 dark:hover:text-gray-300')}
            >
              <Pin className={clsx('w-4 h-4', r.pinned && 'fill-current')} />
            </button>
          )}
          {r.can_rollback && (
            <button
              onClick={(e) => { e.stopPropagation(); onRollback(); }}
              className="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded-md border border-amber-300 dark:border-amber-700 text-amber-700 dark:text-amber-400 hover:bg-amber-50 dark:hover:bg-amber-900/20 whitespace-nowrap"
            >
              <RotateCcw className="w-3.5 h-3.5" /> Roll back to this
            </button>
          )}
        </td>
      </tr>
      {expanded && (
        <tr>
          <td colSpan={8} className="px-4 pb-4 pt-0 text-xs">
            <div className="rounded-lg bg-gray-50 dark:bg-gray-800/50 p-3 grid sm:grid-cols-2 gap-x-6 gap-y-1">
              <div><span className="text-muted">Image:</span> <code className="break-all">{r.image ?? '—'}</code></div>
              <div><span className="text-muted">Source:</span> <code className="break-all">{r.source_ref ?? '—'}</code></div>
              <div><span className="text-muted">Container port:</span> {r.container_port ?? '—'}</div>
              <div><span className="text-muted">Health check:</span> {r.health_check_path ?? '—'}</div>
              <div><span className="text-muted">Deployed by:</span> {r.deployed_by ?? '—'}</div>
              <div>
                <span className="text-muted">Env vars:</span>{' '}
                {r.has_config_snapshot ? (r.env_keys.join(', ') || 'none') : 'not recorded (older release)'}
              </div>
              {r.error && (
                <div className="sm:col-span-2 mt-2 text-red-700 dark:text-red-400 whitespace-pre-wrap">
                  {r.error}
                </div>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

// ── Cleanup policy card ──────────────────────────────────────

function CleanupCard({ siteId }: { siteId: string }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [custom, setCustom] = useState(false);
  const [draft, setDraft] = useState<RetentionPolicy | null>(null);
  const [report, setReport] = useState<RetentionSiteReport | null>(null);
  const { data } = useQuery({
    queryKey: ['retention', siteId],
    queryFn: () => api.getSiteRetention(siteId),
  });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['retention', siteId] });
    qc.invalidateQueries({ queryKey: ['releases', siteId] });
  };
  const save = useMutation({
    mutationFn: () => api.setSiteRetention(siteId, custom ? draft : null),
    onSuccess: () => { setEditing(false); refresh(); },
  });
  const run = useMutation({
    mutationFn: (dryRun: boolean) => api.runSiteRetention(siteId, dryRun),
    onSuccess: (r) => { setReport(r); if (!r.dry_run) refresh(); },
  });
  if (!data) return null;

  const startEdit = () => {
    setCustom(!!data.override);
    setDraft({ ...data.policy });
    setReport(null);
    setEditing(true);
  };
  const inherited = !data.override;
  const toClean = data.summary.to_clean;

  return (
    <div className="card p-4" data-testid="cleanup-card">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <h3 className="text-heading text-sm flex items-center gap-2">
            <Trash2 className="w-4 h-4 text-muted" /> Release cleanup
            <span className="text-[11px] font-normal px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-muted">
              {inherited ? 'platform policy' : 'custom for this site'}
            </span>
          </h3>
          <p className="text-xs text-muted mt-1">{describePolicy(data.policy)}.</p>
          <p className="text-xs mt-1">
            {toClean
              ? <span className="text-amber-700 dark:text-amber-400">{toClean} release{toClean === 1 ? '' : 's'} will be cleaned up at the next run (hourly and after each deploy).</span>
              : <span className="text-muted">Nothing to clean up.</span>}
            {data.summary.pinned > 0 && <span className="text-muted"> {data.summary.pinned} pinned.</span>}
            {data.summary.cleaned > 0 && <span className="text-muted"> {data.summary.cleaned} already cleaned up.</span>}
          </p>
        </div>
        {!editing && (
          <div className="flex gap-2 shrink-0">
            <button onClick={startEdit}
              className="text-xs px-3 py-1.5 rounded-md border border-gray-300 dark:border-gray-600 hover:bg-gray-50 dark:hover:bg-gray-800">
              Edit policy
            </button>
            <button onClick={() => run.mutate(true)} disabled={run.isPending}
              className="text-xs px-3 py-1.5 rounded-md border border-gray-300 dark:border-gray-600 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50">
              Preview
            </button>
            <button
              onClick={() => { if (confirm(`Clean up ${toClean} release(s) now? Their images are deleted and they can no longer be rolled back to.`)) run.mutate(false); }}
              disabled={run.isPending || !toClean}
              className="text-xs px-3 py-1.5 rounded-md bg-amber-600 text-white hover:bg-amber-500 disabled:opacity-50">
              {run.isPending ? 'Working\u2026' : 'Clean up now'}
            </button>
          </div>
        )}
      </div>

      {report && !editing && <CleanupReport report={report} onClose={() => setReport(null)} />}
      {run.isError && <p className="text-xs text-red-600 mt-2">{(run.error as Error).message}</p>}

      {editing && draft && (
        <div className="mt-4 border-t border-gray-200 dark:border-gray-700 pt-4 space-y-4">
          <div className="flex gap-4 text-sm">
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="radio" checked={!custom} onChange={() => setCustom(false)} />
              Use the platform policy
            </label>
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="radio" checked={custom} onChange={() => setCustom(true)} />
              Custom policy for this site
            </label>
          </div>
          {custom
            ? <RetentionPolicyForm value={draft} onChange={setDraft} limits={data.limits} />
            : <p className="text-xs text-muted">Changes to the platform policy (Settings) apply to this site.</p>}
          {save.isError && <p className="text-xs text-red-600">{(save.error as Error).message}</p>}
          <div className="flex justify-end gap-2">
            <button onClick={() => setEditing(false)}
              className="text-sm px-3 py-1.5 rounded-md border border-gray-300 dark:border-gray-600">Cancel</button>
            <button onClick={() => save.mutate()} disabled={save.isPending}
              className="text-sm px-3 py-1.5 rounded-md bg-blue-600 text-white hover:bg-blue-500 disabled:opacity-50">
              {save.isPending ? 'Saving\u2026' : 'Save'}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

export function CleanupReport({ report, onClose }: { report: RetentionSiteReport; onClose: () => void }) {
  const removed = report.cleaned.filter((c) => c.removed).length;
  return (
    <div className="mt-3 rounded-lg bg-gray-50 dark:bg-gray-800/50 p-3 text-xs space-y-1" data-testid="cleanup-report">
      <div className="flex justify-between">
        <strong>
          {report.dry_run ? 'Preview: ' : ''}
          {report.cleaned.length
            ? `${report.dry_run ? 'would clean' : 'cleaned'} ${report.cleaned.length} release(s), ` +
              `${removed} image(s) ${report.dry_run ? 'to delete' : 'deleted'}, ` +
              `${report.dry_run ? 'freeing' : 'freed'} up to ${formatBytes(report.bytes_freed)}`
            : 'Nothing to clean up'}
        </strong>
        <button onClick={onClose} className="text-muted hover:underline">close</button>
      </div>
      {report.cleaned.map((c) => (
        <div key={c.version} className="text-muted">
          v{c.version}: {c.reasons.join(', ')}
          {c.note ? ` \u2014 ${c.note}` : c.removed ? ` \u2014 ${formatBytes(c.bytes)}` : ''}
        </div>
      ))}
      {report.errors.map((e) => <div key={e} className="text-red-600 dark:text-red-400">{e}</div>)}
    </div>
  );
}

// ── Rollback dialog ──────────────────────────────────────────

const DONE = new Set(['succeeded', 'failed', 'cancelled']);

function ChangeLine({ label, from, to }: { label: string; from?: unknown; to?: unknown }) {
  return (
    <li className="flex items-center gap-2 flex-wrap">
      <span className="text-muted w-24 shrink-0">{label}</span>
      <code className="text-xs break-all">{String(from ?? '—')}</code>
      <ArrowRight className="w-3 h-3 text-faint shrink-0" />
      <code className="text-xs break-all">{String(to ?? '—')}</code>
    </li>
  );
}

function ChangesList({ changes }: { changes: RollbackChanges }) {
  const env = changes.env;
  const any = Object.keys(changes).length > 0;
  return (
    <ul className="space-y-1.5 text-sm">
      {changes.image && <ChangeLine label="Image" from={shortImage(changes.image.from)} to={shortImage(changes.image.to)} />}
      {changes.container_port && <ChangeLine label="Port" {...changes.container_port} />}
      {changes.health_check_path && <ChangeLine label="Health path" {...changes.health_check_path} />}
      {env && (
        <li className="flex items-start gap-2">
          <span className="text-muted w-24 shrink-0">Env vars</span>
          <span className="flex flex-col gap-1">
            <EnvChips changes={env} />
            {!env.restored && <span className="text-xs text-muted">(kept as they are now)</span>}
          </span>
        </li>
      )}
      {!any && <li className="text-muted">No differences from what's running.</li>}
    </ul>
  );
}

/** Confirm, run and follow a rollback. Leave `version` undefined for "the previous good release". */
export function RollbackDialog({
  siteId, version, onClose,
}: { siteId: string; version?: number; onClose: () => void }) {
  const qc = useQueryClient();
  const [restoreEnv, setRestoreEnv] = useState(true);
  const [runId, setRunId] = useState<string | null>(null);

  const preview = useQuery({
    queryKey: ['rollback-preview', siteId, version ?? null, restoreEnv],
    queryFn: () => api.previewRollback(siteId, { version, restoreEnv }),
    enabled: !runId,
    retry: false,
  });

  const run = useMutation({
    mutationFn: () => api.rollbackSite(siteId, {
      version: preview.data?.target.version ?? version, restoreEnv,
    }),
    onSuccess: (res) => {
      setRunId(res.pipeline_run_id);
      qc.invalidateQueries({ queryKey: ['pipelines', siteId] });
    },
  });

  const pipeline = useQuery({
    queryKey: ['pipeline', runId],
    queryFn: () => api.getPipeline(runId!),
    enabled: !!runId,
    refetchInterval: (q) => (q.state.data && DONE.has(q.state.data.status) ? false : 1500),
  });
  const finished = pipeline.data && DONE.has(pipeline.data.status);
  const ok = pipeline.data?.status === 'succeeded';
  const failedStage = pipeline.data?.stages?.find((s) => s.status === 'failed');

  useEffect(() => {
    if (!finished) return;
    for (const key of ['site', 'site-status', 'releases', 'deployments', 'pipelines', 'env']) {
      qc.invalidateQueries({ queryKey: [key, siteId] });
    }
  }, [finished, qc, siteId]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && (!runId || finished)) onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [runId, finished, onClose]);

  const p = preview.data;
  const envDiff = p?.changes.env;
  const hasEnvDiff = !!envDiff && (envDiff.added.length + envDiff.removed.length + envDiff.changed.length > 0);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm" role="dialog" aria-modal="true">
      <div className="card p-6 max-w-lg w-full mx-4 max-h-[90vh] overflow-y-auto">
        <div className="flex items-center gap-3 mb-4">
          <div className="w-10 h-10 rounded-full bg-amber-500/10 flex items-center justify-center shrink-0">
            <RotateCcw className="w-5 h-5 text-amber-500" />
          </div>
          <div>
            <h3 className="text-heading font-semibold">
              {p ? `Roll back to v${p.target.version}` : 'Roll back'}
            </h3>
            {p?.current && (
              <p className="text-xs text-muted mt-0.5">
                Currently live: v{p.current.version} · target deployed {when(p.target.deployed_at)}
              </p>
            )}
          </div>
        </div>

        {!runId && (
          <>
            {preview.isLoading && <p className="text-sm text-muted">Checking what would change…</p>}
            {preview.isError && (
              <p className="text-sm text-red-600 dark:text-red-400">{(preview.error as Error).message}</p>
            )}
            {p && (
              <>
                <h4 className="text-xs font-semibold uppercase tracking-wide text-muted mb-2">What changes</h4>
                <ChangesList changes={p.changes} />

                {(hasEnvDiff || !restoreEnv) && (
                  <label className="flex items-start gap-2 mt-4 text-sm cursor-pointer">
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={restoreEnv}
                      onChange={(e) => setRestoreEnv(e.target.checked)}
                    />
                    <span>
                      Restore v{p.target.version}'s env vars
                      <span className="block text-xs text-muted">
                        Untick to keep today's values (e.g. a rotated secret) and only roll back the code.
                      </span>
                    </span>
                  </label>
                )}

                {p.warnings.length > 0 && (
                  <div className="mt-4 rounded-lg border border-amber-300 dark:border-amber-700 bg-amber-50 dark:bg-amber-900/20 p-3 space-y-1">
                    {p.warnings.map((w) => (
                      <p key={w} className="text-xs text-amber-800 dark:text-amber-300 flex gap-1.5">
                        <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" /> {w}
                      </p>
                    ))}
                  </div>
                )}

                <p className="text-xs text-muted mt-4">
                  No rebuild — the old image is started and health-checked. If it doesn't come up, the current
                  version keeps serving.
                </p>
              </>
            )}
            {run.isError && (
              <p className="text-sm text-red-600 dark:text-red-400 mt-3">{(run.error as Error).message}</p>
            )}
          </>
        )}

        {runId && (
          <div className="text-sm space-y-3" data-testid="rollback-progress">
            {!finished && (
              <p className="flex items-center gap-2">
                <Loader2 className="w-4 h-4 animate-spin" />
                Rolling back… {pipeline.data?.stages?.find((s) => s.status === 'running')?.name ?? 'starting'}
              </p>
            )}
            {finished && ok && (
              <p className="flex items-center gap-2 text-green-700 dark:text-green-400">
                <CheckCircle className="w-4 h-4" /> Rolled back. v{p?.target.version}'s code is live.
              </p>
            )}
            {finished && !ok && (
              <div className="text-red-700 dark:text-red-400">
                <p className="flex items-center gap-2">
                  <XCircle className="w-4 h-4" /> Rollback {pipeline.data?.status}.
                </p>
                {failedStage?.error && <p className="text-xs mt-1 whitespace-pre-wrap">{failedStage.error}</p>}
              </div>
            )}
          </div>
        )}

        <div className="flex items-center justify-end gap-2 mt-6">
          {(!runId || finished) && (
            <button
              onClick={onClose}
              className="px-4 py-2 text-sm rounded-lg border border-gray-300 dark:border-white/10 hover:border-gray-400 dark:hover:border-white/20"
            >
              {finished ? 'Close' : 'Cancel'}
            </button>
          )}
          {!runId && (
            <button
              onClick={() => run.mutate()}
              disabled={!p || run.isPending}
              className="px-4 py-2 text-sm rounded-lg bg-amber-600 text-white hover:bg-amber-500 disabled:opacity-50"
            >
              {run.isPending ? 'Starting…' : p ? `Roll back to v${p.target.version}` : 'Roll back'}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
