import { atom } from 'nanostores'

import type { DesktopAgentRoster } from '@/global'
import { zerothName } from '@/lib/saas-brand'

// Undefined is the stock Desktop. Null is the SaaS personal space.
export const $saasProfileScope = atom<string | null | undefined>(undefined)

// Capture the revision rather than comparing names: A → B → A is a new view.
let revision = 0
$saasProfileScope.listen(() => {
  revision++
})

export function saasViewRevision() {
  return revision
}

export function isSaaSEnterpriseProfile(profile: string | null | undefined): boolean {
  return /^saas-tenant-[a-f0-9]{20}-[a-f0-9]{20}$/.test(profile ?? '')
}

export function saasProfileVisible(profile: string | null | undefined): boolean {
  const scope = $saasProfileScope.get()
  if (scope === undefined) {
    return true
  }
  return scope === null ? !isSaaSEnterpriseProfile(profile) : isSaaSEnterpriseProfile(profile) && !!profile?.startsWith(scope)
}

export function visibleProfiles<T>(values?: Record<string, T>) {
  if (!values || $saasProfileScope.get() === undefined) {return values}

  return Object.fromEntries(Object.entries(values).filter(([name]) => saasProfileVisible(name)))
}

export function saasAgentLabel(profile: string, label?: string) {
  if ($saasProfileScope.get() === undefined) {return label}
  if (profile.trim().toLowerCase() === 'default') {return label?.trim() || zerothName}
  if (!isSaaSEnterpriseProfile(profile)) {return label}

  return label?.trim() && label !== profile ? label : '企业助手'
}

export function visibleRoster(roster: DesktopAgentRoster): DesktopAgentRoster {
  if ($saasProfileScope.get() === undefined) {return roster}

  const agents = roster.agents
    .filter(agent => saasProfileVisible(agent.profile) && saasProfileVisible(agent.targetProfile || agent.profile))
    .map(agent => {
      if (!isSaaSEnterpriseProfile(agent.profile)) {return agent}
      const displayName = saasAgentLabel(agent.profile, agent.profileMetadata?.display_name)

      return { ...agent, profileMetadata: { ...agent.profileMetadata, display_name: displayName } }
    })

  return { ...roster, agents }
}
