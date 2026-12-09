import type { RetentionPolicy } from '../api/client';

type NumKey = Exclude<keyof RetentionPolicy, 'enabled'>;

const FIELDS: { key: NumKey; label: string; unit: string; help: string }[] = [
  { key: 'keep_last', label: 'Keep the last', unit: 'releases', help: 'The newest releases, whatever their age. At least 1.' },
  { key: 'keep_within_days', label: 'Keep everything from the last', unit: 'days', help: 'Every release in this window. 0 = off.' },
  { key: 'keep_daily', label: 'One per day for', unit: 'days', help: 'The newest release of each of the last N days that had one.' },
  { key: 'keep_weekly', label: 'One per week for', unit: 'weeks', help: 'The newest release of each of the last N weeks that had one.' },
  { key: 'keep_monthly', label: 'One per month for', unit: 'months', help: 'The newest release of each of the last N months that had one.' },
  { key: 'max_age_days', label: 'Never keep by date beyond', unit: 'days', help: 'Caps the day/week/month rules. "Keep the last" and pinned releases still apply. 0 = no cap.' },
];

export function RetentionPolicyForm({
  value, onChange, limits, disabled,
}: {
  value: RetentionPolicy;
  onChange: (p: RetentionPolicy) => void;
  limits?: Record<string, { min: number; max: number }>;
  disabled?: boolean;
}) {
  return (
    <div className="space-y-3">
      <label className="flex items-center gap-2 text-sm cursor-pointer">
        <input
          type="checkbox"
          checked={value.enabled}
          disabled={disabled}
          onChange={(e) => onChange({ ...value, enabled: e.target.checked })}
        />
        Clean up old releases automatically
      </label>
      <div className={`grid sm:grid-cols-2 gap-x-6 gap-y-3 ${value.enabled ? '' : 'opacity-50'}`}>
        {FIELDS.map((f) => (
          <div key={f.key}>
            <label className="flex items-center gap-2 text-sm" htmlFor={`ret-${f.key}`}>
              <span className="w-48 shrink-0">{f.label}</span>
              <input
                id={`ret-${f.key}`}
                type="number"
                className="border dark:border-gray-600 rounded w-20 px-2 py-1 text-sm dark:bg-gray-800 dark:text-gray-200 disabled:opacity-60"
                min={limits?.[f.key]?.min ?? 0}
                max={limits?.[f.key]?.max}
                value={value[f.key]}
                disabled={disabled || !value.enabled}
                onChange={(e) => onChange({ ...value, [f.key]: Math.max(0, parseInt(e.target.value || '0', 10)) })}
              />
              <span className="text-muted text-xs">{f.unit}</span>
            </label>
            <p className="text-[11px] text-faint mt-0.5">{f.help}</p>
          </div>
        ))}
      </div>
      <p className="text-xs text-muted">
        A release is kept if any rule keeps it. The live release and pinned releases are always kept; failed
        releases never are. Cleaning a release up deletes its image (here and in the engine's registry) and its
        uploaded source if nothing else uses them; its history stays, but it can no longer be rolled back to.
      </p>
    </div>
  );
}
