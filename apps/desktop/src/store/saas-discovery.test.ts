import { afterEach, expect, it, vi } from 'vitest'

import * as api from '@/api/client'
import { getProfiles } from '@/api/profiles'
import { listSidebarSessions, searchSessions } from '@/api/sessions'
import type { DesktopAgentRoster } from '@/global'

import { $fleetRoster, refreshFleetRoster } from './fleet-roster'
import { $profiles, $profilesByConnection } from './profile'
import { $saasProfileScope, visibleRoster } from './saas-profile-scope'
import { $sessions, setSessions } from './session'
import { sidebarSnapshotScopeKey } from './sidebar-snapshot'

const prefix = 'saas-tenant-0123456789abcdef0123-'
const agent = prefix + '11111111111111111111'
const other = agent.replace('012345', 'abcdef')
const roster: DesktopAgentRoster = {
  agents: ['default', agent, other].map(profile => ({
    profile, connectionKind: 'local', connectionLabel: 'Local', connectionId: 'local', handle: profile,
    profileMetadata: { display_name: '销售助手' }
  })),
  sources: []
}

afterEach(() => {
  $saasProfileScope.set(undefined)
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('keeps identical display names distinct by workspace and rejects a foreign target alias', () => {
  $saasProfileScope.set(null)
  const personal = sidebarSnapshotScopeKey('local', 'all')
  expect(visibleRoster(roster).agents.map(row => row.profile)).toEqual(['default'])
  $saasProfileScope.set(prefix)
  expect(sidebarSnapshotScopeKey('local', 'all')).not.toBe(personal)
  expect(visibleRoster(roster).agents).toEqual([roster.agents[1]])
  expect(visibleRoster({ ...roster, agents: [{ ...roster.agents[1]!, targetProfile: 'default' }] }).agents).toEqual([])
})

it('discards an old roster after a round trip without dropping the latest result', async () => {
  $saasProfileScope.set(prefix)
  let finish!: (value: DesktopAgentRoster) => void
  const pending = new Promise<DesktopAgentRoster>(resolve => { finish = resolve })
  const getAgentRoster = vi.fn().mockReturnValueOnce(pending).mockResolvedValue(roster)
  vi.stubGlobal('window', { hermesDesktop: { getAgentRoster } })
  const earlier = refreshFleetRoster()
  $saasProfileScope.set(null)
  $saasProfileScope.set(prefix)
  await refreshFleetRoster()
  finish({ agents: [], sources: [] })
  await earlier
  expect($fleetRoster.get()?.agents.map(item => item.profile)).toEqual([agent])
})

it('filters profiles, recovery notices, sidebar metadata and optimistic rows on a switch', async () => {
  $saasProfileScope.set(prefix)
  vi.stubGlobal('window', {})
  const items = ['default', agent, other].map(name => ({ name, profile: name, id: name }))
  const slice = { sessions: items, profiles_usage: { default: {}, [agent]: {} }, errors: [{ profile: other }] }
  vi.spyOn(api, 'hermesApi').mockResolvedValueOnce({ profiles: items, unfinished_deletes: items })
    .mockResolvedValueOnce({ recents: slice, cron: slice, messaging: slice, storage: { [other]: 'corrupt' } })
  const result = await getProfiles()
  expect(result.profiles).toMatchObject([{ name: agent, display_name: '企业助手' }])
  expect(result.unfinished_deletes).toMatchObject([{ name: agent }])
  const page = await listSidebarSessions({
    recentsProfile: 'all', recentsLimit: 40, recentsExclude: [], cronLimit: 10, messagingLimit: 10, messagingExclude: []
  })
  expect(page.recents.profiles_usage).toEqual({ [agent]: {} })
  expect(page.recents.errors).toEqual([])
  expect(page.storage).toEqual({})
  expect(page.messaging.sessions.map(row => row.id)).toEqual([agent])
  $profiles.set(result.profiles)
  $profilesByConnection.set(new Map([['local', result.profiles]]))
  setSessions(page.recents.sessions)
  $saasProfileScope.set(null)
  expect($sessions.get()).toEqual([])
  expect($profilesByConnection.get().size).toBe(0)
  expect($profiles.get()).toEqual([])
  setSessions(page.recents.sessions)
  expect($sessions.get()).toEqual([])
})

it('drops late search hits even when the same space was reselected', async () => {
  const request = vi.spyOn(api, 'hermesApi').mockResolvedValue({ results: [{ profile: agent }, { profile: 'default' }] })
  $saasProfileScope.set(prefix)
  expect(await searchSessions('sales', 'default')).toEqual({ results: [] })
  expect(request).not.toHaveBeenCalled()
  const earlier = searchSessions('sales', agent)
  $saasProfileScope.set(null)
  $saasProfileScope.set(prefix)
  expect(await earlier).toEqual({ results: [] })
  expect(await searchSessions('sales', agent)).toEqual({ results: [{ profile: agent }] })
})
