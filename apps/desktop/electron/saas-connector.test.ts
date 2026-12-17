import { expect, it, vi } from 'vitest'

import { runConnectorAction } from './saas-connector'
import type { ReleaseScope } from './saas-release'

const scope: ReleaseScope = {
  user_id: '11111111-1111-4111-8111-111111111111',
  tenant_id: '22222222-2222-4222-8222-222222222222',
  membership_id: '33333333-3333-4333-8333-333333333333',
  department_id: '44444444-4444-4444-8444-444444444444',
  prefix: 'saas-tenant-aaaaaaaaaaaaaaaaaaaa-',
  hermesHome: 'C:/isolated-hermes'
}
const release = '55555555-5555-4555-8555-555555555555'
const connector = '66666666-6666-4666-8666-666666666666'

it('posts authenticated revocation within the selected enterprise scope', async () => {
  const openExternal = vi.fn()
  const post = vi.fn()
  await runConnectorAction(scope, { action: 'revoke', release, connector }, 'Bearer fresh', openExternal, post)
  expect(openExternal).not.toHaveBeenCalled()
  expect(post).toHaveBeenCalledOnce()
  expect(post.mock.calls[0][0]).toContain('/api/v1/tenants/' + scope.tenant_id + '/connectors/' + connector + '/revoke?')
  expect(post.mock.calls[0][0]).toContain('release_id=' + release)
  expect(post.mock.calls[0][1]).toEqual({ Authorization: 'Bearer fresh' })
})

it('opens only the scoped first party authorization page', async () => {
  const openExternal = vi.fn()
  const post = vi.fn()
  await runConnectorAction(scope, { action: 'authorize', release, connector }, '', openExternal, post)
  expect(openExternal).toHaveBeenCalledOnce()
  expect(openExternal.mock.calls[0][0]).toContain('/enterprise/' + scope.tenant_id + '/connectors/' + connector + '/authorize?')
  expect(post).not.toHaveBeenCalled()
})

it('rejects untrusted paths before calling a host or account endpoint', async () => {
  const post = vi.fn()
  await expect(runConnectorAction(
    scope, { action: 'revoke', release: 'https://attacker.example', connector }, 'Bearer x', vi.fn(), post
  )).rejects.toThrow('Invalid connector')
  expect(post).not.toHaveBeenCalled()
})
