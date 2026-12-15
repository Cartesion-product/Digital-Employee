import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'

import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import type { SaaSAccountContext } from './saas-account-types'
import { createSaaSSpaceController, createSaaSSpaceStorage } from './saas-spaces'

const company = {
  tenant_id: 'company',
  membership_id: 'membership',
  tenant_name: '甲企业',
  status: 'active',
  role: 'employee',
  departments: [{ id: 'sales', name: '销售部' }, { id: 'finance', name: '财务部' }],
  billing_department_id: null,
  permissions: []
} satisfies SaaSAccountContext['memberships'][number]
const selection = { kind: 'enterprise', tenant_id: 'company', membership_id: 'membership', department_id: 'sales' } as const
const personal = { kind: 'personal' }
let directory: string
let context: SaaSAccountContext

beforeEach(() => {
  directory = mkdtempSync(path.join(tmpdir(), 'hermes-saas-selection-'))
  context = { user_id: 'worker', personal_workspace_id: 'personal', platform_permissions: [], memberships: [company] }
})

afterEach(() => rmSync(directory, { recursive: true, force: true }))

it('revalidates an explicit department and restores it from disk after recreation', async () => {
  const scope = () => createSaaSSpaceController(createSaaSSpaceStorage(directory), async () => context, vi.fn())
  expect((await scope().read()).selection).toEqual(personal)
  await scope().select(selection)
  expect((await scope().read()).selection).toEqual(selection)
  await expect(scope().select({ ...selection, department_id: 'different' })).rejects.toThrow('department-changed')
  expect((await scope().read()).selection).toEqual(selection)
})

it('falls back to personal when a recorded department, membership or tenant changes', async () => {
  const storage = createSaaSSpaceStorage(directory)
  const controller = createSaaSSpaceController(storage, async () => context, vi.fn())
  const invalidate = async (memberships: SaaSAccountContext['memberships'], issue: string) => {
    storage.write(selection)
    context = { ...context, memberships }
    expect(await controller.read()).toMatchObject({ selection: personal, issue })
    expect(storage.read()).toEqual(personal)
  }
  await invalidate([{ ...company, departments: [company.departments[1]] }], 'department-changed')
  await invalidate([{ ...company, status: 'suspended' }], 'enterprise-suspended')
  await invalidate([{ ...company, membership_id: 'new-membership' }], 'membership-ended')
})

it('keeps the current selection if leave fails and resets it after a successful leave', async () => {
  const storage = createSaaSSpaceStorage(directory)
  storage.write(selection)
  const leave = vi.fn().mockRejectedValueOnce(new Error('last_tenant_admin')).mockImplementation(() => {
    context = { ...context, memberships: [] }
  })
  const controller = createSaaSSpaceController(storage, async () => context, leave)
  await expect(controller.leaveEnterprise()).rejects.toThrow('last_tenant_admin')
  expect(storage.read()).toEqual(selection)
  expect(await controller.leaveEnterprise()).toMatchObject({ selection: personal, issue: 'left-enterprise' })
  expect(leave).toHaveBeenLastCalledWith('company')
})
