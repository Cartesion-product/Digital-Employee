import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { SaaSAccountSettings } from './saas-account-settings'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('shows the authorized account, supports logout, and restores the saved account when reopened', async () => {
  const account = { id: 'user', email: 'employee@example.com', personal_workspace_id: 'personal' }
  const bridge = {
    account: vi.fn().mockResolvedValueOnce(null).mockResolvedValueOnce(account),
    signIn: vi.fn().mockResolvedValue(account),
    signOut: vi.fn().mockResolvedValue(undefined),
    cancel: vi.fn()
  }
  vi.stubGlobal('hermesDesktop', { saasAccount: bridge })
  const first = render(<SaaSAccountSettings />)
  await waitFor(() =>
    expect((screen.getByRole('button', { name: '在浏览器中登录' }) as HTMLButtonElement).disabled).toBe(false)
  )
  fireEvent.click(screen.getByRole('button', { name: '在浏览器中登录' }))
  expect(await screen.findByText(account.email)).toBeTruthy()
  expect(bridge.signIn).toHaveBeenCalledTimes(1)

  first.unmount()
  render(<SaaSAccountSettings />)
  expect(await screen.findByText(account.email)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '退出数字员工账号' }))
  expect(await screen.findByRole('button', { name: '在浏览器中登录' })).toBeTruthy()
  expect(bridge.signOut).toHaveBeenCalledTimes(1)
})
