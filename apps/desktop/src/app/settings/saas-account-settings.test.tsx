import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { createSaaSAccountStore } from '@/store/saas-account'

import { SaaSAccountSettings, SaaSAccountStartup } from './saas-account-settings'

const account = { id: 'user', email: 'employee@example.com', personal_workspace_id: 'personal' }
const signedOut = { account: null, needsAuthorization: false }

function bridge() {
  return {
    enabled: true,
    account: vi.fn().mockResolvedValue(null),
    session: vi.fn().mockResolvedValue(signedOut),
    context: vi.fn(),
    space: vi.fn(),
    selectSpace: vi.fn(),
    leaveEnterprise: vi.fn(),
    openJoin: vi.fn().mockResolvedValue(undefined),
    openEnterprise: vi.fn().mockResolvedValue(undefined),
    signIn: vi.fn().mockResolvedValue(account),
    signOut: vi.fn().mockResolvedValue({ revoked: true }),
    cancel: vi.fn().mockResolvedValue(undefined),
    openWorkspace: vi.fn().mockResolvedValue(undefined)
  }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('shows the signed-in account and enterprise departments in settings', async () => {
  const native = bridge()
  const context = {
    user_id: account.id,
    personal_workspace_id: account.personal_workspace_id,
    platform_permissions: [],
    memberships: [{
      membership_id: 'member',
      tenant_id: 'tenant',
      tenant_name: '甲企业',
      status: 'active',
      role: 'admin',
      departments: [{ id: 'sales', name: '销售部' }],
      permissions: ['catalog.read', 'tenant.departments.manage'],
      billing_department_id: 'sales'
    }]
  }
  native.space.mockResolvedValue({ context, selection: { kind: 'personal' }, issue: null })
  native.selectSpace.mockImplementation(async selection => ({ context, selection, issue: null }))
  vi.stubGlobal('hermesDesktop', { saasAccount: native })
  render(
    <SaaSAccountStartup>
      <SaaSAccountSettings />
    </SaaSAccountStartup>
  )
  const startup = await screen.findByRole('button', { name: '在浏览器中登录' })
  expect(screen.getAllByRole('button')).toEqual([startup])
  native.session.mockResolvedValue({ account, needsAuthorization: false, workspace: 'ready' })
  fireEvent.click(startup)
  expect(await screen.findByText(account.email)).toBeTruthy()
  expect(await screen.findByText('甲企业 · 企业管理员')).toBeTruthy()
  expect(screen.getByRole('option', { name: '销售部' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '选择企业空间' }))
  expect(await screen.findByText('已选择：甲企业')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '选择个人空间' }))
  expect(await screen.findByText('已选择：个人空间')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '接受企业邀请' }))
  expect(native.openJoin).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: '企业管理' }))
  expect(native.openEnterprise).toHaveBeenCalledTimes(1)
  expect(native.signIn).toHaveBeenCalledTimes(1)

  const settings = screen.getByRole('region', { name: '数字员工账号' })
  fireEvent.click(within(settings).getByRole('button', { name: '退出数字员工账号' }))
  expect(await screen.findByRole('button', { name: '在浏览器中登录' })).toBeTruthy()
  expect(screen.queryByText('甲企业 · 企业管理员')).toBeNull()
  expect(native.signOut).toHaveBeenCalledTimes(1)
})

it('queues the workspace launch when authorization publishes before it releases the account operation', async () => {
  const native = bridge()
  const controller = createSaaSAccountStore(native)
  native.session.mockResolvedValue({ account, needsAuthorization: false, workspace: 'restart-required' })
  let opened: Promise<void> | undefined
  const unsubscribe = controller.state.listen(state => {
    if (state.phase === 'signed-in') {
      opened = controller.openWorkspace()
    }
  })

  await controller.signIn()
  await opened
  unsubscribe()
  expect(native.openWorkspace).toHaveBeenCalledTimes(1)
  expect(native.openWorkspace).toHaveBeenCalledWith(undefined)
})

it('restores a session, distinguishes expiry from offline, and single-flights reauthorization', async () => {
  const native = bridge()
  const controller = createSaaSAccountStore(native)
  native.session.mockResolvedValueOnce({ account, needsAuthorization: false })
  await controller.read()
  expect(controller.state.get()).toMatchObject({ phase: 'signed-in', account })

  native.session.mockRejectedValueOnce(new Error('offline'))
  await controller.read()
  expect(controller.state.get()).toMatchObject({ phase: 'unavailable', account })
  native.session.mockResolvedValueOnce({ account: null, needsAuthorization: true })
  await controller.read()
  expect(controller.state.get()).toMatchObject({ phase: 'reauthorize', account: null })

  native.session.mockResolvedValue({ account, needsAuthorization: false })
  await Promise.all([controller.signIn(), controller.signIn()])
  expect(native.signIn).toHaveBeenCalledTimes(1)
  expect(controller.state.get().account).toEqual(account)
})

it('can retry after cancellation and choose local-only logout when offline', async () => {
  const native = bridge()
  const controller = createSaaSAccountStore(native)
  let rejectSignIn: (error: Error) => void = () => undefined
  native.signIn.mockImplementationOnce(
    () =>
      new Promise((_, reject) => {
        rejectSignIn = reject
      })
  )
  native.cancel.mockImplementationOnce(async () => {
    rejectSignIn(new Error('saas_account_cancelled'))
  })

  const attempt = controller.signIn()
  expect(controller.state.get().phase).toBe('waiting')
  await controller.cancel()
  await attempt
  expect(controller.state.get()).toMatchObject({ phase: 'signed-out', notice: 'cancelled' })
  native.session.mockResolvedValue({ account, needsAuthorization: false })
  await controller.signIn()

  native.signOut.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({ revoked: false })
  await controller.signOut()
  expect(controller.state.get()).toMatchObject({ phase: 'unavailable', account })
  await Promise.all([controller.signOut(true), controller.signOut(true)])
  expect(native.signOut).toHaveBeenCalledTimes(2)
  expect(native.signOut).toHaveBeenLastCalledWith(true)
  expect(controller.state.get()).toEqual({ phase: 'signed-out', account: null, notice: 'local-only' })
})

it('applies a queued logout after an in-flight identity check', async () => {
  const native = bridge()
  const controller = createSaaSAccountStore(native)
  let finishRead!: (value: { account: typeof account; needsAuthorization: boolean }) => void
  native.session.mockImplementationOnce(() => new Promise(resolve => { finishRead = resolve }))

  const reading = controller.read()
  const leaving = controller.signOut()
  expect(native.signOut).not.toHaveBeenCalled()
  finishRead({ account, needsAuthorization: false })
  await Promise.all([reading, leaving])
  expect(controller.state.get()).toMatchObject({ account: null, phase: 'signed-out' })
})


it('ignores an older space read after choosing a different space', async () => {
  const native = bridge()
  const controller = createSaaSAccountStore(native)
  const context = {
    user_id: account.id, personal_workspace_id: account.personal_workspace_id, platform_permissions: [], memberships: []
  }
  let restore!: (value: unknown) => void
  native.session.mockResolvedValue({ account, needsAuthorization: false, workspace: 'ready' })
  native.space.mockReturnValueOnce(new Promise(resolve => { restore = resolve }))
  await controller.read()
  const older = controller.readSpace()
  const selection = { kind: 'enterprise', tenant_id: 'company', membership_id: 'membership', department_id: 'sales' } as const
  native.selectSpace.mockResolvedValue({ context, selection, issue: null })
  await controller.selectSpace(selection)
  restore({ context, selection: { kind: 'personal' }, issue: null })
  await older
  expect(controller.spaceState.get().snapshot?.selection).toEqual(selection)
})
