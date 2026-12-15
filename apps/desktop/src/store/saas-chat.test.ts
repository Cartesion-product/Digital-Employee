import { beforeEach, describe, expect, it, vi } from 'vitest'

import { prepareSaaSChat } from './saas-chat'
import { $saasProfileScope, saasProfileVisible } from './saas-profile-scope'

const fixture = vi.hoisted(() => ({
  account: { id: 'account', email: 'employee@example.com', personal_workspace_id: 'personal-workspace' },
  enterprise: { kind: 'enterprise', tenant_id: 'company', membership_id: 'member', department_id: 'sales' },
  personal: { kind: 'personal' },
  enterpriseProfile: 'saas-tenant-0123456789abcdef0123-0123456789abcdef0123',
  storeRead: vi.fn(),
  selection: vi.fn(),
  start: vi.fn(),
  bind: vi.fn(),
  profiles: vi.fn(),
  createProfile: vi.fn()
}))

vi.mock('@/api/client', () => ({
  capabilityScoped: (scope: object) => scope,
  hermesApi: fixture.profiles
}))
vi.mock('@/api/profiles', () => ({ createProfile: fixture.createProfile }))
vi.mock('@/store/saas-account', () => ({
  saasAccountController: () => ({
    readSpace: fixture.storeRead,
    spaceState: { get: () => ({ snapshot: { selection: fixture.selection() } }) },
    state: { get: () => ({ account: fixture.account, phase: 'signed-in', workspace: 'ready' }) }
  })
}))

describe('SaaS conversation ownership', () => {
  const personalRoute = { connectionId: 'local', profile: 'research' }

  beforeEach(() => {
    vi.resetAllMocks()
    vi.stubGlobal('window', { hermesDesktop: { saasAccount: { startTask: fixture.start, bindTask: fixture.bind } } })
    fixture.selection.mockReturnValue(fixture.enterprise)
    fixture.profiles.mockResolvedValue({ profiles: [] })
    fixture.start.mockImplementation(input => Promise.resolve({
      owner: { task_id: input.request_id + '-owner' },
      profile: input.space.kind === 'enterprise' ? fixture.enterpriseProfile : input.profile
    }))
  })

  it('keeps the captured enterprise route and task when a switch returns before session creation', async () => {
    let release = () => {}
    fixture.profiles.mockImplementationOnce(() => new Promise(resolve => {
      release = () => resolve({ profiles: [] })
    }))
    const pending = prepareSaaSChat('enterprise-request', personalRoute, 'research')
    await vi.waitFor(() => expect(fixture.profiles).toHaveBeenCalled())
    fixture.selection.mockReturnValue(fixture.personal)
    const personal = await prepareSaaSChat('personal-request', personalRoute, 'research')
    release()
    const enterprise = await pending

    expect(enterprise?.route).toEqual({ connectionId: 'local', mode: 'local', profile: fixture.enterpriseProfile })
    expect(personal?.route).toEqual(personalRoute)
    expect(fixture.createProfile).toHaveBeenCalledWith({
      name: fixture.enterpriseProfile, clone_from_default: false,
      mirror_credentials: false, share_auth: false, no_skills: true
    }, { connectionId: 'local' })
    await personal?.bind?.('personal-session')
    await enterprise?.bind?.('enterprise-session')
    expect(fixture.bind.mock.calls.map(([task]) => [task.profile, task.sessionId, task.taskId])).toEqual([
      ['research', 'personal-session', 'personal-request-owner'],
      [fixture.enterpriseProfile, 'enterprise-session', 'enterprise-request-owner']
    ])
  })

  it('rejects a revoked enterprise request without creating a personal chat', async () => {
    fixture.start.mockRejectedValue(new Error('task_department_unavailable'))
    await expect(prepareSaaSChat('request', personalRoute, 'research')).rejects.toThrow('task_department_unavailable')
    expect(fixture.storeRead).toHaveBeenCalled()
    expect(fixture.createProfile).not.toHaveBeenCalled()
  })

  it('excludes personal and other enterprise Profiles from the selected enterprise list', () => {
    const profile = fixture.enterpriseProfile
    const scope = profile.slice(0, -20)
    try {
      $saasProfileScope.set(scope)
      expect(['default', 'research', profile, profile.replace('0123456789', 'aaaaaaaaaa')]
        .filter(saasProfileVisible)).toEqual([profile])
      $saasProfileScope.set(null)
      expect(['default', 'research', profile].filter(saasProfileVisible)).toEqual(['default', 'research'])
    } finally {
      $saasProfileScope.set(undefined)
    }
  })
})
