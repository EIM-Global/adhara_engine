import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Trash2 } from 'lucide-react';
import { api } from '../api/client';
import type { RetentionPolicy, RetentionRunAll } from '../api/client';
import { RetentionPolicyForm } from './RetentionPolicyForm';
import { describePolicy, formatBytes } from '../lib/retention';

/** Platform-wide release cleanup policy (Settings page). Sites inherit it unless they set their own. */
export default function PlatformRetentionCard() {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({ queryKey: ['platform-retention'], queryFn: api.getPlatformRetention });
  const [draft, setDraft] = useState<RetentionPolicy | null>(null);
  const [report, setReport] = useState<RetentionRunAll | null>(null);

  const save = useMutation({
    mutationFn: (p: RetentionPolicy) => api.setPlatformRetention(p),
    onSuccess: (res) => {
      qc.setQueryData(['platform-retention'], res);
      qc.invalidateQueries({ queryKey: ['retention'] });
      qc.invalidateQueries({ queryKey: ['releases'] });
      setDraft(null);
    },
  });
  const run = useMutation({
    mutationFn: (dryRun: boolean) => api.runPlatformRetention(dryRun),
    onSuccess: (r) => {
      setReport(r);
      if (!r.dry_run) {
        qc.invalidateQueries({ queryKey: ['retention'] });
        qc.invalidateQueries({ queryKey: ['releases'] });
      }
    },
  });

  const value = draft ?? data?.policy;
  const dirty = !!draft && JSON.stringify(draft) !== JSON.stringify(data?.policy);

  return (
    <div className="card p-5 mb-8" data-testid="platform-retention">
      <div className="flex items-center gap-2 mb-1">
        <Trash2 className="w-5 h-5 text-amber-600 dark:text-amber-400" />
        <h2 className="text-heading text-lg">Release cleanup</h2>
      </div>
      <p className="text-sm text-muted mb-4">
        Old releases keep their images so they can be rolled back to. This policy decides how many stay; the
        rest are cleaned up hourly and after each deploy. Sites can override it on their Releases tab.
      </p>
      {isLoading || !value ? (
        <p className="text-sm text-muted">Loading...</p>
      ) : (
        <>
          <RetentionPolicyForm value={value} onChange={setDraft} limits={data?.limits} />
          <p className="text-xs text-muted mt-3">{describePolicy(value)}.</p>
          {save.isError && <p className="text-sm text-red-600 mt-2">{(save.error as Error).message}</p>}
          <div className="flex flex-wrap gap-2 mt-4">
            <button
              onClick={() => draft && save.mutate(draft)}
              disabled={!dirty || save.isPending}
              className="px-4 py-2 text-sm rounded-lg bg-blue-600 text-white hover:bg-blue-500 disabled:opacity-50"
            >
              {save.isPending ? 'Saving...' : 'Save policy'}
            </button>
            {dirty && (
              <button onClick={() => setDraft(null)}
                className="px-4 py-2 text-sm rounded-lg border border-gray-300 dark:border-gray-600">Discard</button>
            )}
            {data && (
              <button onClick={() => setDraft({ ...data.defaults })}
                className="px-4 py-2 text-sm rounded-lg border border-gray-300 dark:border-gray-600">Reset to defaults</button>
            )}
            <span className="flex-1" />
            <button onClick={() => run.mutate(true)} disabled={run.isPending || dirty}
              title={dirty ? 'Save the policy first' : 'Show what every site would clean up'}
              className="px-4 py-2 text-sm rounded-lg border border-gray-300 dark:border-gray-600 disabled:opacity-50">
              Preview all sites
            </button>
            <button
              onClick={() => { if (confirm('Clean up old releases on every site now? Their images are deleted.')) run.mutate(false); }}
              disabled={run.isPending || dirty}
              className="px-4 py-2 text-sm rounded-lg bg-amber-600 text-white hover:bg-amber-500 disabled:opacity-50"
            >
              {run.isPending ? 'Working...' : 'Clean up now'}
            </button>
          </div>
          {run.isError && <p className="text-sm text-red-600 mt-2">{(run.error as Error).message}</p>}
          {report && (
            <div className="mt-4 rounded-lg bg-gray-50 dark:bg-gray-800/50 p-3 text-sm" data-testid="platform-cleanup-report">
              <p className="font-medium">
                {report.dry_run ? 'Preview: ' : ''}
                {report.releases_cleaned
                  ? `${report.dry_run ? 'would clean' : 'cleaned'} ${report.releases_cleaned} release(s) across ` +
                    `${report.sites.filter((s) => s.cleaned.length).length} site(s), ` +
                    `${report.dry_run ? 'freeing' : 'freed'} up to ${formatBytes(report.bytes_freed)}`
                  : `Nothing to clean up (${report.sites_checked} sites checked)`}
              </p>
              {report.registry_gc && <p className="text-xs text-muted">Registry garbage collection: {report.registry_gc}</p>}
              <ul className="mt-2 space-y-0.5 text-xs text-muted">
                {report.sites.map((s) => (
                  <li key={s.site_id}>
                    <strong>{s.site}</strong>: {s.cleaned.map((c) => `v${c.version}`).join(', ') || 'nothing'}
                    {s.bytes_freed ? ` (${formatBytes(s.bytes_freed)})` : ''}
                    {s.errors.map((e) => <span key={e} className="block text-red-600 dark:text-red-400">{e}</span>)}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}
