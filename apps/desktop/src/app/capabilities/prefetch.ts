import { getProfiles, getSkills, getToolsets } from '@/hermes'
import { queryClient } from '@/lib/query-client'
import { $activeGatewayProfile } from '@/store/profile'
import { $saasProfileScope, saasProfileVisible } from '@/store/saas-profile-scope'

import { CAPABILITY_PROFILES_KEY } from './scope-selector'
import { skillsQueryKey } from './skills/skills-data'
import { toolsetsQueryKey } from './toolsets/toolsets-data'

/** Warm what the Capabilities page reads before it can lay out (the installed Skills and Tools lists
 *  its tabs count and the Tools tab waits on, and the scope roster) for the scope it opens on, under
 *  the page's own keys, so a rail click paints its final layout from the cache. The ~100k-row skill
 *  feed is not warmed: parsing it would block the idle window it runs in. */
const PREFETCH_STALE_MS = 30_000

export async function prefetchCapabilitiesInventory(): Promise<void> {
  const scope = $activeGatewayProfile.get() ?? null
  const space = $saasProfileScope.get()
  if (!saasProfileVisible(scope)) {return}

  await Promise.all([
    queryClient.prefetchQuery({
      queryFn: () => getSkills(scope),
      queryKey: skillsQueryKey(scope),
      staleTime: PREFETCH_STALE_MS
    }),
    queryClient.prefetchQuery({
      queryFn: () => getToolsets(scope),
      queryKey: toolsetsQueryKey(scope),
      staleTime: PREFETCH_STALE_MS
    }),
    queryClient.prefetchQuery({
      queryFn: () => getProfiles(),
      queryKey: space === undefined ? CAPABILITY_PROFILES_KEY : [...CAPABILITY_PROFILES_KEY, space],
      staleTime: PREFETCH_STALE_MS
    })
  ])
}
