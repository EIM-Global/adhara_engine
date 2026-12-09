import { useId } from 'react';
import clsx from 'clsx';

/** Adhara star mark: a four-point gold star on a midnight tile. */
export function BrandMark({ size = 28, className, tile = true }: { size?: number; className?: string; tile?: boolean }) {
  const id = useId().replace(/:/g, '');
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      className={clsx('flex-shrink-0', className)}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={`g${id}`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#f6e3a6" />
          <stop offset="0.5" stopColor="#e3c56b" />
          <stop offset="1" stopColor="#b8892a" />
        </linearGradient>
        <radialGradient id={`r${id}`} cx="0.5" cy="0.5" r="0.5">
          <stop offset="0" stopColor="#e3c56b" stopOpacity="0.35" />
          <stop offset="1" stopColor="#e3c56b" stopOpacity="0" />
        </radialGradient>
      </defs>
      {tile && (
        <>
          <rect x="0.5" y="0.5" width="31" height="31" rx="8" fill="#0a0b10" />
          <rect x="0.5" y="0.5" width="31" height="31" rx="8" fill="none" stroke="#e3c56b" strokeOpacity="0.35" />
          <circle cx="16" cy="16" r="11" fill={`url(#r${id})`} />
        </>
      )}
      <path
        d="M16 4.5 C16.9 11.6 20.4 15.1 27.5 16 C20.4 16.9 16.9 20.4 16 27.5 C15.1 20.4 11.6 16.9 4.5 16 C11.6 15.1 15.1 11.6 16 4.5 Z"
        fill={`url(#g${id})`}
      />
      <circle cx="24.5" cy="7.5" r="1.1" fill="#f6e3a6" opacity="0.85" />
    </svg>
  );
}

/** Mark plus "Adhara Engine" wordmark, for dark backgrounds. */
export function BrandLockup({ size = 28, className }: { size?: number; className?: string }) {
  return (
    <span className={clsx('inline-flex items-center gap-2.5', className)}>
      <BrandMark size={size} />
      <span className="font-display text-[1.05rem] font-semibold tracking-tight text-white">
        Adhara <span className="text-gold-gradient">Engine</span>
      </span>
    </span>
  );
}
