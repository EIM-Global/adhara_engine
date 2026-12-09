import { useQuery } from '@tanstack/react-query';
import { getEngineInfo } from '../api/client';
import type { EngineInfo } from '../api/client';

/** Public engine info (platform domain, HTTPS, token presets). Cached for a minute. */
export function useEngineInfo() {
  return useQuery({ queryKey: ['engine-info'], queryFn: getEngineInfo, staleTime: 60_000 });
}

/** Public URL of a site: {site}.{workspace}.{tenant}.{platform domain}. */
export function siteUrlFor(
  site: { slug: string; workspace_slug: string; tenant_slug: string },
  info?: EngineInfo | null,
): string {
  const domain = info?.platform_domain || 'localhost';
  const scheme = info?.sites_https ? 'https' : 'http';
  return `${scheme}://${site.slug}.${site.workspace_slug}.${site.tenant_slug}.${domain}`;
}
