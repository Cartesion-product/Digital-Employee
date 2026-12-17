import { LOCAL_CONNECTION_ID } from '@hermes/shared'
import { atom } from 'nanostores'

import type {
  SaaSAccountBridge,
  SaaSCatalogResponse,
  SaaSConnectorAction,
  SaaSReleasePreview,
  SaaSUpdateResolution,
  SaaSUpdateResult
} from '../../electron/saas-account-types'

interface CatalogState {
  page: SaaSCatalogResponse | null
  loading: boolean
  awaitingAuthorization?: boolean
  connectorBusy?: boolean
  error?: string
  queue: string[]
  failures: Record<string, string>
}

const empty = (): CatalogState => ({ page: null, loading: false, queue: [], failures: {} })

// Each page refreshes model permissions for all visible rows. Only submit a
// replacement while the preferred model is still unavailable to this member.
export function replacementModel(page: SaaSCatalogResponse, item: SaaSReleasePreview, choice?: string) {
  return choice && !page.models.includes(item.model_preference || page.default) && page.models.includes(choice)
    ? choice
    : undefined
}

export function canInstall(page: SaaSCatalogResponse, item: SaaSReleasePreview, choice?: string) {
  return (
    !item.profile &&
    !item.error &&
    (page.models.includes(item.model_preference || page.default) || !!replacementModel(page, item, choice))
  )
}

export function releaseProblem(error: unknown) {
  const message = String(error)
  if (message.includes('release_client_outdated')) {
    return '请升级桌面端后重试。'
  }
  if (message.includes('release_profile_conflict')) {
    return '本地已有同名目录。请先检查已有助手，原文件已保留。'
  }
  if (message.includes('release_model_denied')) {
    return '模型权限已变化，请刷新目录后选择可用模型。'
  }
  if (message.includes('release_update_conflict')) {
    return '本地文件和新版本都已修改，请先处理冲突。'
  }
  if (message.includes('release_update_not_newer')) {
    return '当前已是最新版本，请刷新目录。'
  }
  if (message.includes('release_rollback_missing')) {
    return '回退版本已撤回或不再对当前部门开放。'
  }
  if (message.includes('release_update_recovery_required')) {
    return '上次更新未完成，请重启桌面端后重试。'
  }
  if (/release_download|saas_account_unavailable|network|timeout|terminated|aborted/i.test(message)) {
    return '下载中断，请检查网络后重试。'
  }
  if (/ENOSPC|EACCES|EPERM|EBUSY|EROFS|release_disk/.test(message)) {
    return '写入失败，请检查磁盘空间和目录权限后重试。'
  }
  if (/release_scope_changed|release_changed|not_found|unavailable|forbidden/.test(message)) {
    return '助手或使用权限已变更，请刷新目录。'
  }
  if (message.includes('release_')) {
    return '签名或文件校验失败，请刷新目录或联系企业管理员。'
  }
  return '安装未完成，请重试。'
}

async function connectAssistant(profile: string): Promise<boolean> {
  const { capabilityScoped, hermesApi } = await import('@/api/client')
  const result = await hermesApi<{ ready: boolean }>({
    ...capabilityScoped({ connectionId: LOCAL_CONNECTION_ID, profile: 'default', authHost: true }),
    path: '/api/saas/installed/' + encodeURIComponent(profile) + '/activate',
    method: 'POST',
    timeoutMs: 12_000
  })
  return result.ready
}

export function createCatalogStore(
  bridge: Pick<SaaSAccountBridge, 'catalog' | 'installRelease' | 'updateRelease' | 'rollbackRelease' | 'connectorAction'>,
  activate = connectAssistant
) {
  const state = atom<CatalogState>(empty())
  let generation = 0
  function reset() {
    generation++
    state.set(empty())
  }
  async function read(more = false) {
    const { page, loading, queue } = state.get()
    if (!bridge.catalog || loading || queue.length || (more && !page?.next_cursor)) {
      return
    }
    const previous = more ? page : null
    const revision = ++generation
    state.set({ ...empty(), page: previous, loading: true, failures: more ? state.get().failures : {} })
    try {
      const next = await bridge.catalog(previous?.next_cursor ?? undefined)
      if (revision !== generation) {
        return
      }
      const items = previous ? [...previous.items, ...next.items] : next.items
      state.set({ ...state.get(), page: { ...next, items }, loading: false })
    } catch {
      if (revision === generation) {
        state.set({ ...state.get(), loading: false, error: '无法读取部门助手，请检查网络或企业权限。离职后本地文件保留，可切换至个人空间。' })
      }
    }
  }

  async function connectorAction(input: SaaSConnectorAction) {
    const { page, queue, loading, connectorBusy } = state.get()
    if (loading || connectorBusy || queue.length ||
        !page?.items.some(row => row.id === input.release && row.connectors.some(c => c.id === input.connector))) {
      return
    }
    const revision = generation
    state.set({ ...state.get(), connectorBusy: true, awaitingAuthorization: false, error: undefined })
    try {
      if (!bridge.connectorAction) {throw new Error('Connector actions unavailable')}
      await bridge.connectorAction(input)
      if (revision !== generation) {return}
      state.set({ ...state.get(), connectorBusy: false, awaitingAuthorization: input.action === 'authorize' })
      if (input.action === 'revoke') {await read()}
    } catch {
      if (revision === generation) {
        state.set({
          ...state.get(),
          connectorBusy: false,
          error: input.action === 'authorize'
            ? '未能打开授权页，请检查账号和企业权限后重试。'
            : '撤销未完成，请刷新目录确认授权状态。'
        })
      }
    }
  }

  async function ready(profile: string) {
    const revision = generation
    const available = () => revision === generation && state.get().page?.items.some(row => row.profile === profile)
    if (!available()) {
      return false
    }
    const connected = await activate(profile).catch(() => false)
    return connected && !!available()
  }

  async function install(ids: string[], choices: Record<string, string>) {
    const { page, loading, queue } = state.get()
    if (!page || loading || queue.length || !bridge.installRelease) {
      return
    }
    const selected = page.items.filter(item => ids.includes(item.id) && canInstall(page, item, choices[item.id]))
    const revision = generation
    state.set({ ...state.get(), queue: selected.map(item => item.id) })
    for (const item of selected) {
      if (revision !== generation) {
        return
      }
      const failures = { ...state.get().failures }
      delete failures[item.id]
      try {
        const result = await bridge.installRelease({
          id: item.id,
          manifest_sha256: item.manifest_sha256,
          model: replacementModel(page, item, choices[item.id])
        })
        if (revision !== generation) {
          return
        }
        const current = state.get().page!
        const items = current.items.map(row =>
          row.id === item.id ? { ...row, profile: result.profile, installedModel: result.model } : row
        )
        state.set({ ...state.get(), page: { ...current, items } })
        // A committed copy is usable even if the gateway is temporarily offline.
        // Ask the owner to rescan now. Opening a chat can retry without re-downloading.
        await ready(result.profile)
        if (revision !== generation) {
          return
        }
      } catch (error) {
        if (revision !== generation) {
          return
        }
        failures[item.id] = releaseProblem(error)
      }
      state.set({ ...state.get(), queue: state.get().queue.slice(1), failures })
    }
  }

  async function update(
    id: string,
    profile: string,
    resolutions: Record<string, SaaSUpdateResolution> = {},
    model?: string
  ): Promise<SaaSUpdateResult | undefined> {
    const { page, loading, queue } = state.get()
    if (!page || loading || queue.length || !bridge.updateRelease) {
      return
    }
    const item = page.items.find(row => row.id === id)
    if (!item || !item.updateAvailable || !profile) {
      return
    }
    const revision = generation
    state.set({ ...state.get(), queue: [id] })
    const failures = { ...state.get().failures }
    delete failures[id]
    try {
      const result = await bridge.updateRelease({
        id,
        manifest_sha256: item.manifest_sha256,
        profile,
        model,
        resolutions
      })
      if (revision !== generation) {
        return result
      }
      if (result.status === 'updated') {
        const current = state.get().page
        if (current) {
          state.set({
            ...state.get(),
            page: {
              ...current,
              items: current.items.map(row =>
                row.id === id
                  ? {
                      ...row,
                      profile: result.profile,
                      installedVersion: result.version,
                      installedModel: result.model,
                      updateAvailable: false
                    }
                  : row
              )
            }
          })
        }
      }
      return result
    } catch (error) {
      if (revision === generation) {
        failures[id] = releaseProblem(error)
      }
      return
    } finally {
      if (revision === generation) {
        state.set({ ...state.get(), queue: [], failures })
      }
    }
  }

  async function rollback(profile: string, releaseId?: string): Promise<SaaSUpdateResult | undefined> {
    const { page, loading, queue } = state.get()
    if (!page || loading || queue.length || !bridge.rollbackRelease || !profile) {
      return
    }
    const revision = generation
    state.set({ ...state.get(), queue: [profile] })
    try {
      const result = await bridge.rollbackRelease({ profile, release_id: releaseId })
      if (revision === generation) {
        state.set({ ...state.get(), queue: [] })
      }
      return result
    } catch (error) {
      if (revision === generation) {
        const failures = { ...state.get().failures, [profile]: releaseProblem(error) }
        state.set({ ...state.get(), queue: [], failures })
      }
      return
    }
  }
  return { state, reset, read, install, update, rollback, ready, connectorAction }
}
