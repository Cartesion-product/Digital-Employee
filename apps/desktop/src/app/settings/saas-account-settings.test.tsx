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

it('uses the same account state at startup and in settings', async () => {
  const native = bridge()
  vi.stubGlobal('hermesDesktop', { saasAccount: native })
  render(
    <SaaSAccountStartup>
      <SaaSAccountSettings />
    </SaaSAccountStartup>
  )
  const startup = await screen.findByRole('button', { name: '在浏览器中登录' })
  native.session.mockResolvedValue({ account, needsAuthorization: false })
  fireEvent.click(startup)
  expect(await screen.findByText(account.email)).toBeTruthy()
  expect(native.signIn).toHaveBeenCalledTimes(1)

  const settings = screen.getByRole('region', { name: '数字员工账号' })
  fireEvent.click(within(settings).getByRole('button', { name: '退出数字员工账号' }))
  expect(await screen.findByRole('button', { name: '在浏览器中登录' })).toBeTruthy()
  expect(native.signOut).toHaveBeenCalledTimes(1)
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
