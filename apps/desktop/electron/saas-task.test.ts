import { expect, it } from 'vitest'

import type { SaaSSession, SaaSTaskOwner, SaaSTaskStart } from './saas-account-types'
import { canStartTask, parseTaskStart, taskOwnerMatches, taskProfile } from './saas-task'

const personal: SaaSTaskStart = {
  request_id: '12345678-1234-1234-1234-123456789012',
  user_id: 'user',
  space: { kind: 'personal' },
  profile: 'default'
}
const owner: SaaSTaskOwner = {
  task_id: 'task',
  user_id: 'user',
  payer_id: 'workspace',
  space: personal.space
}
const session: SaaSSession = {
  account: { id: 'user', email: 'employee@example.com', personal_workspace_id: 'workspace' },
  needsAuthorization: false,
  workspace: 'ready',
  offline: false
}

it('validates a new task against the active account and its server-assigned payer', () => {
  expect(parseTaskStart(personal)).toEqual(personal)
  expect(() => parseTaskStart({ ...personal, request_id: 'bad' })).toThrow('Invalid workspace task')
  expect(canStartTask(session, 'user', false, false)).toBe(true)
  expect(canStartTask(session, 'another-user', false, false)).toBe(false)
  expect(canStartTask(session, 'user', true, false)).toBe(false)
  expect(taskOwnerMatches(owner, 'user', 'workspace', personal.space, false, false)).toBe(true)
  expect(taskOwnerMatches(owner, 'user', 'other', personal.space, false, false)).toBe(false)
})

it('keeps personal profiles and isolates every enterprise profile by tenant membership', () => {
  const prefix = (userId: string, space: Extract<typeof personal.space, { kind: 'enterprise' }>) =>
    'saas-tenant-' + userId + '-' + space.tenant_id + '-' + space.membership_id + '-'
  expect(taskProfile('default', owner, personal.space, prefix)).toEqual({ owner, profile: 'default' })

  const enterprise = {
    kind: 'enterprise',
    tenant_id: 'tenant',
    membership_id: 'membership',
    department_id: 'sales'
  } as const
  const enterpriseOwner = { ...owner, space: enterprise, payer_id: enterprise.tenant_id }
  expect(taskProfile('default', enterpriseOwner, enterprise, prefix).profile).toBe(
    prefix('user', enterprise) + '37a8eec1ce19687d132f'
  )
  expect(taskOwnerMatches(enterpriseOwner, 'user', 'workspace', enterprise, false, false)).toBe(true)
  expect(taskOwnerMatches(enterpriseOwner, 'user', 'workspace', enterprise, false, true)).toBe(false)
})
