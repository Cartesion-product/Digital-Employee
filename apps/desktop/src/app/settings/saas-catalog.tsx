import { LOCAL_CONNECTION_ID } from '@hermes/shared'
import { useStore } from '@nanostores/react'
import {
  IconAlertTriangle,
  IconArrowUpRight,
  IconCheck,
  IconDownload,
  IconRefresh,
  IconRotate2,
  IconShieldCheck
} from '@tabler/icons-react'
import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { canInstall, type createCatalogStore, releaseProblem, replacementModel } from '@/store/saas-catalog'

import type {
  SaaSCatalogResponse,
  SaaSConnectorAction,
  SaaSReleasePreview,
  SaaSUpdateConflict,
  SaaSUpdateResolution
} from '../../../electron/saas-account-types'

interface CatalogProps {
  catalog: ReturnType<typeof createCatalogStore>
  department?: string
  onClose?: () => void
}

export function EnterpriseCatalog({ catalog, department, onClose }: CatalogProps) {
  const { page, loading, error, queue, failures, awaitingAuthorization, connectorBusy } = useStore(catalog.state)
  const [selected, setSelected] = useState<string[]>([])
  const [choices, setChoices] = useState<Record<string, string>>({})
  const [conflicts, setConflicts] = useState<Record<string, SaaSUpdateConflict[]>>({})
  const [resolutions, setResolutions] = useState<Record<string, Record<string, SaaSUpdateResolution>>>({})
  const [opening, setOpening] = useState<string>()
  const [unavailable, setUnavailable] = useState<string>()
  const busy = loading || !!queue.length || !!opening || !!connectorBusy
  useEffect(() => {
    void catalog.read()
  }, [catalog])
  const batch =
    page?.items
      .filter(item => selected.includes(item.id) && canInstall(page, item, choices[item.id]))
      .map(row => row.id) ?? []
  function refresh() {
    setSelected([])
    setChoices({})
    setConflicts({})
    setResolutions({})
    setUnavailable(undefined)
    void catalog.read()
  }
  function profileFor(item: SaaSReleasePreview) {
    return item.profile ?? page?.items.find(row => row.template_id === item.template_id && row.profile)?.profile
  }
  function updateModel(item: SaaSReleasePreview) {
    return replacementModel(page!, item, choices[item.id])
  }
  async function update(item: SaaSReleasePreview) {
    const profile = profileFor(item)
    if (!profile) {
      return
    }
    const result = await catalog.update(item.id, profile, resolutions[item.id], updateModel(item))
    if (result?.status === 'conflict') {
      setConflicts(current => ({ ...current, [item.id]: result.conflicts }))
      return
    }
    if (result?.status === 'updated') {
      setConflicts(current => {
        const next = { ...current }
        delete next[item.id]
        return next
      })
      setResolutions(current => {
        const next = { ...current }
        delete next[item.id]
        return next
      })
      void catalog.read()
    }
  }
  async function rollback(item: SaaSReleasePreview) {
    if (!item.profile) {
      return
    }
    const result = await catalog.rollback(item.profile, item.previousReleaseId)
    if (result?.status === 'rolled_back') {
      void catalog.read()
    }
  }
  async function chat(profile: string) {
    setOpening(profile)
    setUnavailable(undefined)
    try {
      if (!(await catalog.ready(profile))) {
        setUnavailable(profile)
        return
      }
      const { startSimplifiedAgentSession } = await import('../chat/sidebar/simplified-new-session-model')
      if (!catalog.state.get().page?.items.some(item => item.profile === profile)) {
        return
      }
      onClose?.()
      startSimplifiedAgentSession({ connectionId: LOCAL_CONNECTION_ID, profile })
    } catch {
      setUnavailable(profile)
    } finally {
      setOpening(undefined)
    }
  }

  useEffect(() => {
    if (!awaitingAuthorization) {return}
    const refreshStatus = () => void catalog.read()
    window.addEventListener('focus', refreshStatus)
    return () => window.removeEventListener('focus', refreshStatus)
  }, [awaitingAuthorization, catalog])

  return (
    <section aria-label="企业助手目录" className="mt-6 min-w-0 space-y-3 border-t pt-5">
      <div className="flex flex-wrap items-center gap-2">
        <div className="mr-auto min-w-0">
          <h4 className="text-sm font-semibold">企业助手目录</h4>
          <p className="mt-1 text-xs text-muted-foreground">{department} · 安装后可在本机新建会话</p>
        </div>
        <Button aria-label="刷新目录" disabled={busy} onClick={refresh} size="sm" variant="ghost">
          <IconRefresh className={loading ? 'animate-spin' : ''} size={15} />
          刷新
        </Button>
        <Button disabled={busy || !batch.length} onClick={() => void catalog.install(batch, choices)} size="sm">
          <IconDownload size={15} />
          安装已选{batch.length ? ' (' + batch.length + ')' : ''}
        </Button>
      </div>
      {awaitingAuthorization && (
        <p className="text-sm text-muted-foreground" role="status">
          请在浏览器完成授权，返回后会自动刷新。已打开的助手可新建会话加载工具。
        </p>
      )}
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      {loading && (
        <p className="text-sm text-muted-foreground" role="status">
          正在读取部门助手…
        </p>
      )}
      {page && !page.items.length && (
        <p className="rounded-lg border border-dashed p-5 text-center text-sm text-muted-foreground">
          当前部门暂无已发布的助手
        </p>
      )}
      {page && !!page.items.length && (
        <div className="divide-y overflow-hidden rounded-xl border">
          {page.items.map(item => {
            const choice = replacementModel(page, item, choices[item.id]) ?? ''
            const installBlocked =
              !canInstall(page, item, choice) ||
              item.updateAvailable === true ||
              (item.installedVersion !== undefined && item.installedVersion > item.version)
            const currentProfile = profileFor(item)
            const itemConflicts = conflicts[item.id] ?? []
            const itemResolutions = resolutions[item.id] ?? {}
            return (
              <CatalogItem
                busy={busy}
                checked={selected.includes(item.id) && !item.profile && !installBlocked}
                choice={choice}
                conflicts={itemConflicts}
                failure={item.error ? releaseProblem(item.error) : failures[item.id]}
                hasUpdate={item.updateAvailable === true && !!currentProfile}
                item={item}
                key={item.id}
                onAuthorize={catalog.connectorAction}
                onChat={chat}
                onChoice={value => {
                  setChoices(current => ({ ...current, [item.id]: value }))
                  if (!value) {
                    setSelected(current => current.filter(id => id !== item.id))
                  }
                }}
                onInstall={() => void catalog.install([item.id], choices)}
                onResolution={(path, value) =>
                  setResolutions(current => ({
                    ...current,
                    [item.id]: { ...(current[item.id] ?? {}), [path]: value }
                  }))
                }
                onRollback={() => void rollback(item)}
                onToggle={() =>
                  setSelected(current =>
                    selected.includes(item.id)
                      ? current.filter(id => id !== item.id)
                      : [...current, item.id]
                  )
                }
                onUpdate={() => void update(item)}
                opening={opening}
                page={page}
                queue={queue}
                resolutions={itemResolutions}
                resolved={itemConflicts.every(conflict => itemResolutions[conflict.path] !== undefined)}
                unavailable={unavailable}
              />
            )
          })}
        </div>
      )}
      {page?.next_cursor && (
        <Button disabled={busy} onClick={() => void catalog.read(true)} variant="ghost">
          加载更多
        </Button>
      )}
    </section>
  )
}

interface CatalogItemProps {
  item: SaaSReleasePreview
  page: SaaSCatalogResponse
  busy: boolean
  checked: boolean
  choice: string
  conflicts: SaaSUpdateConflict[]
  failure?: string
  hasUpdate: boolean
  opening?: string
  queue: string[]
  resolutions: Record<string, SaaSUpdateResolution>
  resolved: boolean
  unavailable?: string
  onChat: (profile: string) => Promise<void>
  onAuthorize: (input: SaaSConnectorAction) => Promise<void>
  onChoice: (choice: string) => void
  onInstall: () => void
  onResolution: (path: string, value: SaaSUpdateResolution) => void
  onRollback: () => void
  onToggle: () => void
  onUpdate: () => void
}

function CatalogItem({
  busy,
  checked,
  choice,
  conflicts,
  failure,
  hasUpdate,
  item,
  onChat,
  onAuthorize,
  onChoice,
  onInstall,
  onResolution,
  onRollback,
  onToggle,
  onUpdate,
  opening,
  page,
  queue,
  resolutions,
  resolved,
  unavailable
}: CatalogItemProps) {
  const installBlocked =
    !canInstall(page, item, choice) ||
    item.updateAvailable === true ||
    (item.installedVersion !== undefined && item.installedVersion > item.version)
  return (
    <article
      aria-label={item.name + ' v' + item.version}
      className="min-w-0 space-y-2 p-4 text-sm [overflow-wrap:anywhere]"
    >
      <CatalogItemHeader
        busy={busy}
        checked={checked}
        conflicts={conflicts}
        failure={failure}
        hasUpdate={hasUpdate}
        installBlocked={installBlocked}
        item={item}
        onChat={onChat}
        onInstall={onInstall}
        onRollback={onRollback}
        onToggle={onToggle}
        onUpdate={onUpdate}
        opening={opening}
        page={page}
        queue={queue}
        resolved={resolved}
      />
      <ReleaseDetails busy={busy} choice={choice} item={item} onAuthorize={onAuthorize} onChoice={onChoice} page={page} />
      {hasUpdate && (
        <p className="flex items-center gap-1 text-xs text-muted-foreground">
          <IconDownload size={14} />
          当前已安装 v{item.installedVersion}，可更新到 v{item.version}
        </p>
      )}
      {!!conflicts.length && hasUpdate && (
        <ConflictList
          conflicts={conflicts}
          disabled={busy}
          onResolution={onResolution}
          resolutions={resolutions}
        />
      )}
      <CatalogItemFeedback failure={failure} item={item} queue={queue} unavailable={unavailable} />
    </article>
  )
}

interface CatalogItemHeaderProps {
  item: SaaSReleasePreview
  page: SaaSCatalogResponse
  busy: boolean
  checked: boolean
  conflicts: SaaSUpdateConflict[]
  failure?: string
  hasUpdate: boolean
  installBlocked: boolean
  opening?: string
  queue: string[]
  resolved: boolean
  onChat: (profile: string) => Promise<void>
  onInstall: () => void
  onRollback: () => void
  onToggle: () => void
  onUpdate: () => void
}

function CatalogItemHeader({
  busy,
  checked,
  conflicts,
  failure,
  hasUpdate,
  installBlocked,
  item,
  onChat,
  onInstall,
  onRollback,
  onToggle,
  onUpdate,
  opening,
  page,
  queue,
  resolved
}: CatalogItemHeaderProps) {
  const title = item.name + ' v' + item.version
  return (
    <div className="flex flex-wrap items-center gap-2">
      <label className="mr-auto flex min-w-0 items-center gap-2 font-medium">
        {item.profile ? (
          <IconCheck className="shrink-0 text-emerald-600 dark:text-emerald-400" size={17} />
        ) : (
          <input
            aria-label={'选择 ' + title}
            checked={checked}
            className="size-4 shrink-0 accent-primary"
            disabled={busy || installBlocked}
            onChange={onToggle}
            type="checkbox"
          />
        )}
        <span>{item.name}</span>
        <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-muted-foreground">
          v{item.version}
        </span>
      </label>
      <CatalogItemActions
        busy={busy}
        conflicts={conflicts}
        failure={failure}
        hasUpdate={hasUpdate}
        installBlocked={installBlocked}
        item={item}
        onChat={onChat}
        onInstall={onInstall}
        onRollback={onRollback}
        onUpdate={onUpdate}
        opening={opening}
        page={page}
        queue={queue}
        resolved={resolved}
      />
    </div>
  )
}

interface CatalogItemActionsProps {
  item: SaaSReleasePreview
  page: SaaSCatalogResponse
  busy: boolean
  conflicts: SaaSUpdateConflict[]
  failure?: string
  hasUpdate: boolean
  installBlocked: boolean
  opening?: string
  queue: string[]
  resolved: boolean
  onChat: (profile: string) => Promise<void>
  onInstall: () => void
  onRollback: () => void
  onUpdate: () => void
}

function CatalogItemActions({
  busy,
  conflicts,
  failure,
  hasUpdate,
  installBlocked,
  item,
  onChat,
  onInstall,
  onRollback,
  onUpdate,
  opening,
  page,
  queue,
  resolved
}: CatalogItemActionsProps) {
  if (item.profile) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <Button
          disabled={busy || !page.models.length}
          onClick={() => void onChat(item.profile!)}
          size="sm"
          variant="outline"
        >
          {opening === item.profile ? '正在连接…' : '新建会话'}
          <IconArrowUpRight size={14} />
        </Button>
        {item.previousVersion !== undefined && item.previousReleaseId && (
          <Button
            aria-label={'回退到 v' + item.previousVersion}
            disabled={busy}
            onClick={onRollback}
            size="sm"
            variant="ghost"
          >
            <IconRotate2 size={14} />
            回退到 v{item.previousVersion}
          </Button>
        )}
      </div>
    )
  }
  if (hasUpdate) {
    return (
      <Button disabled={busy || !page.models.length || !resolved} onClick={onUpdate} size="sm" variant="outline">
        {conflicts.length ? '确认更新' : '更新'}
      </Button>
    )
  }
  if (item.installedVersion !== undefined && item.installedVersion > item.version) {
    return <span className="text-xs text-muted-foreground">已使用 v{item.installedVersion}</span>
  }
  return (
    <Button disabled={busy || installBlocked} onClick={onInstall} size="sm" variant="outline">
      {installLabel(item, queue, failure)}
    </Button>
  )
}

function CatalogItemFeedback({
  failure,
  item,
  queue,
  unavailable
}: {
  item: SaaSReleasePreview
  failure?: string
  queue: string[]
  unavailable?: string
}) {
  const waiting = queue.includes(item.id)
  return (
    <div aria-live="polite" className="empty:hidden">
      {item.profile && <p className="text-xs text-emerald-600 dark:text-emerald-400">已安装</p>}
      {item.profile && unavailable === item.profile && (
        <p className="text-xs text-destructive" role="alert">
          本机服务暂未接入此助手，安装已保留。请稍后再点「新建会话」。
        </p>
      )}
      {failure && !waiting && (
        <p className="text-xs text-destructive" role="alert">
          {failure}
        </p>
      )}
    </div>
  )
}

function installLabel(item: SaaSReleasePreview, queue: string[], failure?: string) {
  if (queue.includes(item.id)) {
    return queue[0] === item.id ? '正在安装…' : '等待安装'
  }
  if (item.error) {
    return '不可安装'
  }
  return failure ? '重试' : '安装'
}

interface ReleaseDetailsProps {
  item: SaaSReleasePreview
  page: SaaSCatalogResponse
  busy: boolean
  choice: string
  onChoice: (choice: string) => void
  onAuthorize: (input: SaaSConnectorAction) => Promise<void>
}

function ReleaseDetails({ item, page, busy, choice, onAuthorize, onChoice }: ReleaseDetailsProps) {
  const model = item.installedModel || item.model_preference || page.default
  const restricted = !page.models.includes(model)
  return (
    <>
      {item.changes && <p className="text-sm leading-relaxed text-muted-foreground">{item.changes}</p>}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
        {!item.error && (
          <span className="inline-flex items-center gap-1">
            <IconShieldCheck size={14} />
            签名已验证
          </span>
        )}
        <span>{Math.ceil(item.bytes / 1024)} KB</span>
        <span>默认模型 · {page.labels[model] || model || '暂无'}</span>
        <span className="font-mono" title={item.template_id}>
          #{item.template_id.slice(0, 8)}
        </span>
      </div>
      {!!item.skills.length && <p className="text-xs leading-relaxed">技能　{item.skills.join('、')}</p>}
      {item.connectors.map(connector => (
        <ConnectorRow
          busy={busy}
          connector={connector}
          key={connector.id}
          onAction={onAuthorize}
          release={item.id}
        />
      ))}

      {!page.models.length ? (
        <p className="text-xs text-destructive">暂无可用模型，请联系企业管理员。</p>
      ) : (
        restricted &&
        !item.error &&
        (item.profile ? (
          <p className="text-xs text-muted-foreground">原模型已不可用，请在会话中选择其他模型。</p>
        ) : (
          <label className="flex flex-wrap items-center gap-2 text-xs">
            默认模型不可用，请另选
            <select
              className="max-w-full rounded-md border bg-background px-2 py-1"
              disabled={busy}
              onChange={event => onChoice(event.currentTarget.value)}
              value={choice}
            >
              <option value="">选择可用模型</option>
              {page.models.map(code => (
                <option key={code} value={code}>
                  {page.labels[code] || code}
                </option>
              ))}
            </select>
          </label>
        ))
      )}
    </>
  )
}

interface ConflictListProps {
  conflicts: SaaSUpdateConflict[]
  resolutions: Record<string, SaaSUpdateResolution>
  disabled: boolean
  onResolution: (path: string, value: SaaSUpdateResolution) => void
}

function ConflictList({ conflicts, resolutions, disabled, onResolution }: ConflictListProps) {
  return (
    <div className="space-y-2 rounded-lg border border-amber-300/70 bg-amber-50/60 p-3 dark:border-amber-700/60 dark:bg-amber-950/20">
      <p className="flex items-center gap-1 text-xs font-medium text-amber-800 dark:text-amber-200">
        <IconAlertTriangle size={14} />
        本地文件和新版本都已修改，请逐项选择
      </p>
      {conflicts.map(conflict => (
        <label className="flex flex-wrap items-center gap-2 text-xs" key={conflict.path}>
          <code className="min-w-0 flex-1 break-all">{conflict.path}</code>
          <span className="text-muted-foreground">
            本地 {shortHash(conflict.local_sha256)} · 新版 {shortHash(conflict.release_sha256)}
          </span>
          <select
            aria-label={'冲突处理 ' + conflict.path}
            className="rounded-md border bg-background px-2 py-1"
            disabled={disabled}
            onChange={event => onResolution(conflict.path, event.currentTarget.value as SaaSUpdateResolution)}
            value={resolutions[conflict.path] ?? ''}
          >
            <option value="">选择处理方式</option>
            <option value="local">保留本地</option>
            <option value="release">使用新版本</option>
          </select>
        </label>
      ))}
    </div>
  )
}

function shortHash(value: string | null) {
  return value ? value.slice(0, 8) : '不存在'
}

interface ConnectorRowProps {
  connector: SaaSReleasePreview['connectors'][number]
  release: string
  busy: boolean
  onAction: (input: SaaSConnectorAction) => Promise<void>
}

const connectorStates = {
  authorized: '已授权',
  expired: '授权已过期',
  revoked: '授权已撤销',
  required: '待授权',
  unavailable: '等待企业管理员配置',
  unknown: '状态读取失败，请刷新'
}

function ConnectorRow({ connector, release, busy, onAction }: ConnectorRowProps) {
  const [confirm, setConfirm] = useState(false)
  const state = connector.state ?? 'unknown'
  const employee = connector.authorization === 'employee'
  const ready = state === 'authorized'
  const invoke = (action: SaaSConnectorAction['action']) => {
    setConfirm(false)
    void onAction({ action, release, connector: connector.id })
  }
  return (
    <div className="space-y-2 rounded-lg border bg-muted/20 px-3 py-2.5 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <IconShieldCheck className="text-muted-foreground" size={15} />
        <span className="font-medium">{connector.name}</span>
        <span className="text-muted-foreground">{employee ? '员工授权' : '企业代理'}</span>
        <span className={ready ? 'text-emerald-700 dark:text-emerald-400' : 'text-muted-foreground'}>
          {connectorStates[state]}
        </span>
        {ready && connector.expires_at && (
          <span className="text-muted-foreground">{new Date(connector.expires_at).toLocaleDateString()} 到期</span>
        )}
        {employee && !confirm && state !== 'unknown' && (
          <Button
            className="ml-auto"
            disabled={busy}
            onClick={() => ready ? setConfirm(true) : invoke('authorize')}
            size="sm"
            variant={ready ? 'ghost' : 'outline'}
          >
            {ready ? '撤销授权' : state === 'required' ? '去授权' : '重新授权'}
            {!ready && <IconArrowUpRight size={13} />}
          </Button>
        )}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {connector.tools.map(tool => (
          <code className="break-all rounded bg-muted px-1.5 py-0.5" key={tool}>{tool}</code>
        ))}
      </div>
      {confirm && ready && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="mr-auto">本企业内使用此连接的所有助手都将失去你的授权。</span>
          <Button disabled={busy} onClick={() => setConfirm(false)} size="sm" variant="ghost">取消</Button>
          <Button disabled={busy} onClick={() => invoke('revoke')} size="sm" variant="destructive">确认撤销</Button>
        </div>
      )}
    </div>
  )
}
