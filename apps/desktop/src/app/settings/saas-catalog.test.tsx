import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { createCatalogStore } from '@/store/saas-catalog'

import type { SaaSCatalogResponse, SaaSReleasePreview } from '../../../electron/saas-account-types'

import { EnterpriseCatalog } from './saas-catalog'

afterEach(cleanup)

function agent(id: string, model: string | null = null): SaaSReleasePreview {
  return {
    id,
    name: id,
    template_id: id + '-template',
    revision: 1,
    version: 1,
    model_preference: model,
    manifest_sha256: 'hash-' + id,
    sha256: 'archive',
    changes: '首次发布',
    bytes: 777,
    created_at: '',
    skills: ['客户复盘 · 1'],
    connectors: [{ id: 'crm', state: 'required', name: '客户服务', tools: ['customer.read'], authorization: 'employee' }]
  }
}

function page(items: SaaSReleasePreview[], next_cursor: string | null = null): SaaSCatalogResponse {
  return { items, next_cursor, models: ['allowed'], default: 'allowed', labels: { allowed: 'Flash' } }
}

function fixture() {
  const bridge = {
    catalog: vi.fn().mockResolvedValue(page([agent('跟进'), agent('复盘', 'retired')])),
    connectorAction: vi.fn().mockResolvedValue(undefined),
    installRelease: vi.fn().mockResolvedValue({ profile: 'copy', model: 'allowed', existing: false })
  }
  const activate = vi.fn().mockResolvedValue(true)
  return { ...bridge, activate, store: createCatalogStore(bridge, activate) }
}

it('requires a permitted replacement, keeps batch results separate and retries only the failed assistant', async () => {
  const app = fixture()
  app.installRelease.mockRejectedValueOnce(new Error('ENOSPC: private directory'))
  render(<EnterpriseCatalog catalog={app.store} department="销售部" />)
  const first = within(await screen.findByRole('article', { name: '跟进 v1' }))
  const second = within(screen.getByRole('article', { name: '复盘 v1' }))
  expect(first.getByText('customer.read')).toBeTruthy()
  expect(first.getByRole('button', { name: '去授权' })).toBeTruthy()
  expect(second.getByRole<HTMLInputElement>('checkbox').disabled).toBe(true)
  fireEvent.change(second.getByRole('combobox'), { target: { value: 'allowed' } })
  fireEvent.click(first.getByRole('checkbox'))
  fireEvent.click(second.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: /安装已选.*2/ }))
  expect(await second.findByText('已安装')).toBeTruthy()
  expect(app.activate).toHaveBeenCalledWith('copy')
  expect(first.getByRole('alert').textContent).toMatch(/磁盘空间/)
  expect(first.getByRole('alert').textContent).not.toContain('private')
  expect(second.getByText('默认模型 · Flash')).toBeTruthy()
  expect(app.installRelease.mock.calls.map(([input]) => input)).toEqual([
    { id: '跟进', manifest_sha256: 'hash-跟进', model: undefined },
    { id: '复盘', manifest_sha256: 'hash-复盘', model: 'allowed' }
  ])
  fireEvent.click(first.getByRole('button', { name: '重试' }))
  expect(await first.findByText('已安装')).toBeTruthy()
  expect(first.queryByRole('alert')).toBeNull()
  expect(app.installRelease).toHaveBeenCalledTimes(3)
  expect(app.installRelease.mock.calls[2][0].id).toBe('跟进')
})

it('preserves selected rows across pagination and blocks invalid signatures and revoked choices', async () => {
  const app = fixture()
  app.catalog
    .mockResolvedValueOnce(page([agent('甲')], 'next'))
    .mockResolvedValueOnce(page([{ ...agent('乙'), error: 'release_manifest_signature_invalid' }]))
  render(<EnterpriseCatalog catalog={app.store} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '选择 甲 v1' }))
  fireEvent.click(screen.getByRole('button', { name: '加载更多' }))
  expect((await screen.findByRole('alert')).textContent).toContain('签名')
  expect(app.catalog).toHaveBeenLastCalledWith('next')
  expect(screen.getByRole<HTMLInputElement>('checkbox', { name: '选择 甲 v1' }).checked).toBe(true)
  expect(screen.getByRole<HTMLInputElement>('checkbox', { name: '选择 乙 v1' }).disabled).toBe(true)
  app.catalog.mockResolvedValueOnce({ ...page([agent('甲')]), models: [] })
  fireEvent.click(screen.getByRole('button', { name: '刷新目录' }))
  expect(await screen.findByText(/暂无可用模型/)).toBeTruthy()
  expect(screen.getByRole<HTMLButtonElement>('button', { name: /安装已选/ }).disabled).toBe(true)
  expect(app.installRelease).not.toHaveBeenCalled()
})

it('uses the restored default instead of a stale replacement when permissions change during pagination', async () => {
  const app = fixture()
  app.catalog
    .mockResolvedValueOnce(page([agent('复盘', 'original')], 'next'))
    .mockResolvedValueOnce({ ...page([agent('跟进')]), models: ['original'], default: 'original' })
  render(<EnterpriseCatalog catalog={app.store} />)
  fireEvent.change(await screen.findByRole('combobox'), { target: { value: 'allowed' } })
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '加载更多' }))
  await screen.findByRole('article', { name: '跟进 v1' })
  expect(screen.queryByRole('combobox')).toBeNull()
  expect(screen.getByRole<HTMLInputElement>('checkbox', { name: '选择 复盘 v1' }).checked).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: /安装已选.*1/ }))
  expect(await screen.findByText('已安装')).toBeTruthy()
  expect(app.installRelease).toHaveBeenCalledWith({ id: '复盘', manifest_sha256: 'hash-复盘', model: undefined })
})

it('discards late catalog results and stops a queued second install after switching spaces', async () => {
  const app = fixture()
  const lookup = Promise.withResolvers<SaaSCatalogResponse>()
  app.catalog.mockReturnValueOnce(lookup.promise)
  const pending = app.store.read()
  app.store.reset()
  await app.store.read()
  lookup.resolve(page([agent('旧部门')]))
  await pending
  expect(app.store.state.get().page?.items.map(item => item.name)).toEqual(['跟进', '复盘'])
  const copy = Promise.withResolvers<{ profile: string; existing: boolean }>()
  app.installRelease.mockReturnValueOnce(copy.promise)
  const installing = app.store.install(['跟进', '复盘'], { 复盘: 'allowed' })
  expect(app.store.state.get().queue).toEqual(['跟进', '复盘'])
  app.store.reset()
  copy.resolve({ profile: 'old', existing: false })
  await installing
  expect(app.installRelease).toHaveBeenCalledOnce()
  expect(app.store.state.get()).toEqual({ page: null, loading: false, failures: {}, queue: [] })
})

it('keeps installed files available for reconnect and ignores a late gateway after a switch', async () => {
  const app = fixture()
  app.catalog.mockResolvedValue(page([{ ...agent('复盘'), profile: 'copy' }]))
  const close = vi.fn()
  app.activate.mockRejectedValueOnce(new Error('gateway unavailable'))
  render(<EnterpriseCatalog catalog={app.store} onClose={close} />)
  fireEvent.click(await screen.findByRole('button', { name: /新建会话/ }))
  expect((await screen.findByRole('alert')).textContent).toContain('安装已保留')
  expect(close).not.toHaveBeenCalled()
  expect(app.installRelease).not.toHaveBeenCalled()
  cleanup()
  const pending = Promise.withResolvers<boolean>()
  app.activate.mockReturnValueOnce(pending.promise)
  const opening = app.store.ready('copy')
  app.store.reset()
  pending.resolve(true)
  expect(await opening).toBe(false)
  expect(await app.store.ready('copy')).toBe(false)
  expect(app.activate).toHaveBeenCalledTimes(2)
})

it('shows a v2 update, keeps the profile untouched for unresolved conflicts, and submits resolutions', async () => {
  const old = { ...agent('客户跟进'), profile: 'copy', installedVersion: 1, installedModel: 'allowed' }
  const next = {
    ...agent('客户跟进'),
    id: '客户跟进-v2',
    template_id: old.template_id,
    version: 2,
    changes: '第二版更新',
    updateAvailable: true,
    installedVersion: 1,
    installedModel: 'allowed'
  }
  const bridge = {
    catalog: vi.fn().mockResolvedValue(page([old, next])),
    installRelease: vi.fn(),
    updateRelease: vi
      .fn()
      .mockResolvedValueOnce({
        status: 'conflict',
        profile: 'copy',
        conflicts: [
          {
            path: 'SOUL.md',
            base_sha256: 'base',
            local_sha256: 'local',
            release_sha256: 'release'
          }
        ]
      })
      .mockResolvedValueOnce({ status: 'updated', profile: 'copy', version: 2, model: 'allowed' }),
    rollbackRelease: vi.fn()
  }
  const store = createCatalogStore(bridge, vi.fn().mockResolvedValue(true))
  render(<EnterpriseCatalog catalog={store} />)
  const card = within(await screen.findByRole('article', { name: '客户跟进 v2' }))
  fireEvent.click(card.getByRole('button', { name: '更新' }))
  const conflict = await card.findByRole('combobox', { name: '冲突处理 SOUL.md' })
  expect(card.getByRole<HTMLButtonElement>('button', { name: '确认更新' }).disabled).toBe(true)
  fireEvent.change(conflict, { target: { value: 'local' } })
  expect(card.getByRole<HTMLButtonElement>('button', { name: '确认更新' }).disabled).toBe(false)
  fireEvent.click(card.getByRole('button', { name: '确认更新' }))
  expect(await card.findByText('已安装')).toBeTruthy()
  expect(bridge.updateRelease).toHaveBeenCalledTimes(2)
  expect(bridge.updateRelease.mock.calls[1][0]).toMatchObject({
    id: '客户跟进-v2',
    profile: 'copy',
    resolutions: { 'SOUL.md': 'local' }
  })
})

it('refreshes on return from authorization and confirms revocation across assistants', async () => {
  const app = fixture()
  const item = agent('跟进')
  item.connectors[0].state = 'expired'
  app.catalog.mockResolvedValue(page([item]))
  render(<EnterpriseCatalog catalog={app.store} department="销售部" />)
  fireEvent.click(await screen.findByRole('button', { name: '重新授权' }))
  await screen.findByText(/请在浏览器完成授权/)
  expect(app.connectorAction).toHaveBeenCalledWith({ action: 'authorize', release: '跟进', connector: 'crm' })
  item.connectors[0].state = 'authorized'
  fireEvent.focus(window)
  await screen.findByText('已授权')
  expect(screen.queryByText(/远程工具暂未启用/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '撤销授权' }))
  expect(app.connectorAction).toHaveBeenCalledTimes(1)
  item.connectors[0].state = 'revoked'
  fireEvent.click(screen.getByRole('button', { name: '确认撤销' }))
  await screen.findByText('授权已撤销')
  expect(app.connectorAction).toHaveBeenLastCalledWith({ action: 'revoke', release: '跟进', connector: 'crm' })
  app.connectorAction.mockRejectedValueOnce(new Error('private error'))
  fireEvent.click(screen.getByRole('button', { name: '重新授权' }))
  expect((await screen.findByRole('alert')).textContent).toMatch(/未能打开授权页/)
})

it('leaves enterprise proxy credentials to the administrator', async () => {
  const app = fixture()
  const item = agent('跟进')
  item.connectors[0].authorization = 'proxy'
  item.connectors[0].state = 'unavailable'
  app.catalog.mockResolvedValue(page([item]))
  render(<EnterpriseCatalog catalog={app.store} department="销售部" />)
  await screen.findByText('等待企业管理员配置')
  expect(screen.queryByRole('button', { name: /授权/ })).toBeNull()
})
