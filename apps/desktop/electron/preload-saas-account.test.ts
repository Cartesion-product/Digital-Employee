import { expect, it, vi } from 'vitest'

const host = vi.hoisted(() => ({
  exposeInMainWorld: vi.fn(),
  invoke: vi.fn().mockResolvedValue({}),
  sendSync: vi.fn((): unknown => ({}))
}))

vi.mock('electron', () => ({
  contextBridge: { exposeInMainWorld: host.exposeInMainWorld },
  ipcRenderer: { invoke: host.invoke, sendSync: host.sendSync },
  webFrame: {},
  webUtils: {}
}))

it('forwards SaaS billing reads through the account IPC bridge', async (): Promise<void> => {
  await import('./preload')
  const registration = host.exposeInMainWorld.mock.calls.find(([name]): boolean => name === 'hermesDesktop')
  const bridge = registration?.[1] as
    | {
        saasAccount?: { billing?: () => Promise<unknown> }
      }
    | undefined

  expect(bridge?.saasAccount?.billing).toBeTypeOf('function')
  await bridge?.saasAccount?.billing?.()

  expect(host.invoke).toHaveBeenCalledExactlyOnceWith('hermes:saas-account:billing')
})
