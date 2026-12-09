import clsx from 'clsx';

// Status → badge style (see .badge-* in styles/components.css).
const TONE: Record<string, string> = {
  running: 'badge-success',
  live: 'badge-success',
  healthy: 'badge-success',
  succeeded: 'badge-success',
  active: 'badge-success',
  ready: 'badge-success',
  enabled: 'badge-success',
  building: 'badge-warning',
  deploying: 'badge-accent',
  pending: 'badge-neutral',
  queued: 'badge-neutral',
  cancelled: 'badge-neutral',
  disabled: 'badge-neutral',
  expired: 'badge-warning',
  stopped: 'badge-neutral',
  not_found: 'badge-neutral',
  error: 'badge-danger',
  failed: 'badge-danger',
  unhealthy: 'badge-danger',
  revoked: 'badge-danger',
};

const PULSE = new Set(['building', 'deploying']);

export default function StatusBadge({ status }: { status: string }) {
  return (
    <span className={clsx('badge', TONE[status] || 'badge-neutral')}>
      <span
        className={clsx('w-1.5 h-1.5 rounded-full bg-current', PULSE.has(status) && 'animate-pulse')}
        aria-hidden="true"
      />
      {status.replace(/_/g, ' ')}
    </span>
  );
}
