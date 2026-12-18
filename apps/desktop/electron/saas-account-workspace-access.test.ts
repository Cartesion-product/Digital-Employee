import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { afterEach, expect, it, vi } from 'vitest'

import { createSaaSWorkspaceStorage, saasWorkspaceKey } from './saas-workspace'

const account = {
  id: '11111111-1111-4111-8111-111111111111',
  personal_workspace_id: '22222222-2222-4222-8222-222222222222',
  email: 'desktop@example.com'
}
const origin = 'http://127.0.0.1:8012'
const roots: string[] = []

afterEach(() => {
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  vi.doUnmock('electron')
  vi.resetModules()
  for (const root of roots.splice(0)) {
    rmSync(root, { recursive: true, force: true })
  }
})

it('waits for the saved SaaS session before allowing a backend workspace request', async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), 'saas-account-workspace-'))
  roots.push(root)
  vi.stubEnv('HERMES_SAAS_ORIGIN', origin)
  vi.stubEnv('HERMES_SAAS_MODELS', '0')

  const activeKey = saasWorkspaceKey(origin, account)
  const scope = path.join(root, 'saas-workspaces', activeKey)
  mkdirSync(scope, { recursive: true })
  writeFileSync(path.join(root, 'saas-active-workspace'), activeKey)
  writeFileSync(path.join(scope, 'keep-separate'), '1')
  writeFileSync(
    path.join(root, 'saas-account.enc'),
    JSON.stringify({
      origin,
      tokens: { access_token: 'test-access', refresh_token: 'test-refresh' },
      account
    })
  )

  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    expect(String(input)).toBe(origin + '/auth/me')
    return new Response(JSON.stringify(account), { status: 200, headers: { 'Content-Type': 'application/json' } })
  })
  vi.stubGlobal('fetch', fetchMock)
  vi.doMock('electron', () => ({
    app: { getVersion: () => 'test' },
    ipcMain: { handle: vi.fn(), on: vi.fn() },
    safeStorage: {
      encryptString: (value: string) => Buffer.from(value),
      decryptString: (value: Buffer) => value.toString(),
      getSelectedStorageBackend: () => 'os_crypt',
      isEncryptionAvailable: () => true
    },
    shell: { openExternal: vi.fn() }
  }))

  const { assertSaaSWorkspaceAccess, registerSaaSAccount } = await import('./saas-account')
  registerSaaSAccount(
    () => true,
    root,
    createSaaSWorkspaceStorage(root, path.join(root, 'legacy-home')),
    () => {}
  )

  await assertSaaSWorkspaceAccess()

  expect(fetchMock).toHaveBeenCalledTimes(1)
})
