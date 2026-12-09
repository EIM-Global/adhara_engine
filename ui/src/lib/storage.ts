import { Cloud, Database, HardDrive } from 'lucide-react';
import type { StorageKind } from '../api/client';

export const inputCls =
  'w-full border dark:border-gray-600 rounded-lg px-3 py-2 text-sm dark:bg-gray-800 dark:text-gray-200 disabled:opacity-60';

export const KIND_INFO: Record<StorageKind, { label: string; short: string; help: string; icon: typeof Cloud }> = {
  volume: {
    label: 'Docker volume',
    short: 'Volume',
    help: 'Persistent disk on the engine host. Survives restarts, redeploys and rollbacks. Best for app data.',
    icon: Database,
  },
  host_path: {
    label: 'Host folder',
    short: 'Host folder',
    help: 'An existing folder on the engine host, e.g. a NAS mount. Platform admins only, inside allowed folders.',
    icon: HardDrive,
  },
  s3: {
    label: 'S3 bucket',
    short: 'S3',
    help: 'AWS S3 or any S3-compatible store: Cloudflare R2, MinIO, Wasabi, DigitalOcean Spaces, Backblaze B2…',
    icon: Cloud,
  },
  gcs: {
    label: 'Google Cloud Storage',
    short: 'GCS',
    help: 'A Google Cloud Storage bucket, with a service-account key or the engine host’s own Google identity.',
    icon: Cloud,
  },
};
