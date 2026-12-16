import { LOCAL_CONNECTION_ID } from '@hermes/shared'
import { atom } from 'nanostores'

import type { SaaSAccountBridge, SaaSCatalogResponse, SaaSReleasePreview } from '../../electron/saas-account-types'

interface CatalogState {
  page: SaaSCatalogResponse | null
  loading: boolean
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
  bridge: Pick<SaaSAccountBridge, 'catalog' | 'installRelease'>,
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
        state.set({ ...state.get(), loading: false, error: '暂时无法读取部门助手，请检查网络和企业权限。' })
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
  return { state, reset, read, install, ready }
}
