import { atom } from 'nanostores'

// Undefined is the stock Desktop. Null is the SaaS personal space.
export const $saasProfileScope = atom<string | null | undefined>(undefined)

export function isSaaSEnterpriseProfile(profile: string | null | undefined): boolean {
  return /^saas-tenant-[a-f0-9]{20}-[a-f0-9]{20}$/.test(profile ?? '')
}

export function saasProfileVisible(profile: string | null | undefined): boolean {
  const scope = $saasProfileScope.get()
  if (scope === undefined) {
    return true
  }
  return scope === null ? !isSaaSEnterpriseProfile(profile) : !!profile?.startsWith(scope)
}
