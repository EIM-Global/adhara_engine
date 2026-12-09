import type { RetentionPolicy } from '../api/client';

/** One-line summary of a policy, e.g. "last 10 · 1/day for 7 days · 1/week for 4 weeks". */
export function describePolicy(p: RetentionPolicy): string {
  if (!p.enabled) return 'Cleanup off — every release is kept';
  const parts = [`last ${p.keep_last}`];
  if (p.keep_within_days) parts.push(`all from the last ${p.keep_within_days} days`);
  if (p.keep_daily) parts.push(`1/day for ${p.keep_daily} days`);
  if (p.keep_weekly) parts.push(`1/week for ${p.keep_weekly} weeks`);
  if (p.keep_monthly) parts.push(`1/month for ${p.keep_monthly} months`);
  if (p.max_age_days) parts.push(`nothing older than ${p.max_age_days} days`);
  return `Keeps ${parts.join(' · ')}`;
}

export function formatBytes(n?: number | null): string {
  if (!n) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  let v = n;
  while (v >= 1000 && i < units.length - 1) { v /= 1000; i++; }
  return `${v.toFixed(v < 10 && i ? 1 : 0)} ${units[i]}`;
}
