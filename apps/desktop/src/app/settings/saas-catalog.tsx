import { LOCAL_CONNECTION_ID } from '@hermes/shared'
import { useStore } from '@nanostores/react'
import { IconArrowUpRight, IconCheck, IconDownload, IconRefresh, IconShieldCheck } from '@tabler/icons-react'
import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { canInstall, type createCatalogStore, releaseProblem, replacementModel } from '@/store/saas-catalog'

type CatalogProps = {
  catalog: ReturnType<typeof createCatalogStore>
  department?: string
  onClose?: () => void
}

export function EnterpriseCatalog({ catalog, department, onClose }: CatalogProps) {
  const { page, loading, error, queue, failures } = useStore(catalog.state)
  const [selected, setSelected] = useState<string[]>([])
  const [choices, setChoices] = useState<Record<string, string>>({})
  const [opening, setOpening] = useState<string>()
  const [unavailable, setUnavailable] = useState<string>()
  const busy = loading || !!queue.length || !!opening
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
    setUnavailable(undefined)
    void catalog.read()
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
            const model = item.installedModel || item.model_preference || page.default
            const restricted = !page.models.includes(model)
            const choice = replacementModel(page, item, choices[item.id]) ?? ''
            const blocked = !canInstall(page, item, choice)
            const checked = selected.includes(item.id) && !item.profile && !blocked
            const failure = item.error ? releaseProblem(item.error) : failures[item.id]
            const waiting = queue.includes(item.id)
            const title = item.name + ' v' + item.version
            return (
              <article
                aria-label={title}
                className="min-w-0 space-y-2 p-4 text-sm [overflow-wrap:anywhere]"
                key={item.id}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <label className="mr-auto flex min-w-0 items-center gap-2 font-medium">
                    {item.profile ? (
                      <IconCheck className="shrink-0 text-emerald-600 dark:text-emerald-400" size={17} />
                    ) : (
                      <input
                        aria-label={'选择 ' + title}
                        checked={checked}
                        className="size-4 shrink-0 accent-primary"
                        disabled={busy || blocked}
                        onChange={() =>
                          setSelected(current =>
                            checked ? current.filter(id => id !== item.id) : [...current, item.id]
                          )
                        }
                        type="checkbox"
                      />
                    )}
                    <span>{item.name}</span>
                    <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-muted-foreground">
                      v{item.version}
                    </span>
                  </label>
                  {item.profile ? (
                    <Button
                      disabled={busy || !page.models.length}
                      onClick={() => void chat(item.profile!)}
                      size="sm"
                      variant="outline"
                    >
                      {opening === item.profile ? '正在连接…' : '新建会话'}
                      <IconArrowUpRight size={14} />
                    </Button>
                  ) : (
                    <Button
                      disabled={busy || blocked}
                      onClick={() => void catalog.install([item.id], choices)}
                      size="sm"
                      variant="outline"
                    >
                      {waiting
                        ? queue[0] === item.id
                          ? '正在安装…'
                          : '等待安装'
                        : item.error
                          ? '不可安装'
                          : failure
                            ? '重试'
                            : '安装'}
                    </Button>
                  )}
                </div>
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
                {item.connectors.map((connector, index) => (
                  <div className="flex flex-wrap items-center gap-1.5 text-xs" key={index}>
                    {connector.name} · {connector.authorization === 'employee' ? '员工授权' : '企业代理'}
                    {connector.tools.map(tool => (
                      <code className="rounded bg-muted px-1.5 py-0.5" key={tool}>
                        {tool}
                      </code>
                    ))}
                  </div>
                ))}
                {!!item.connectors.length && <p className="text-xs text-muted-foreground">远程工具暂未启用</p>}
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
                        onChange={event => {
                          const value = event.currentTarget.value
                          setChoices(current => ({ ...current, [item.id]: value }))
                          if (!value) {
                            setSelected(current => current.filter(id => id !== item.id))
                          }
                        }}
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
              </article>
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
