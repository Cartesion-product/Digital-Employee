import { useStore } from '@nanostores/react'
import { useEffect, useMemo, useState } from 'react'

import { Button } from '@/components/ui/button'
import type { saasAccountController } from '@/store/saas-account'

import type { SaaSBillingOverview, SaaSModelCallUsage, SaaSSpaceSnapshot } from '../../../electron/saas-account-types'

import { SaaSPurchasePanel } from './saas-purchases'

type Controller = NonNullable<ReturnType<typeof saasAccountController>>
interface LoadState {
  scope: string
  loading: boolean
  error: 'workspace' | 'unavailable' | null
  data: SaaSBillingOverview | null
}
const empty: LoadState = { scope: '', loading: false, error: null, data: null }

function points(units: number, scale: number) {
  if (!Number.isSafeInteger(units) || !Number.isSafeInteger(scale) || scale <= 0) {
    return '暂不可用'
  }
  return (units / scale).toLocaleString('zh-CN', { maximumFractionDigits: 4 })
}

function time(value: string) {
  const parsed = new Date(value)
  return Number.isNaN(parsed.valueOf()) ? '时间未知' : parsed.toLocaleString('zh-CN', { hour12: false })
}

const billingLabels = new Map([
  ['unknown', '待核对'],
  ['reserved', '已预占'],
  ['settled', '已结算'],
  ['released', '已释放预占'],
  ['free', '免费'],
  ['not_sent', '未发送'],
  ['denied', '预算拒绝'],
  ['test', '测试调用'],
  ['unbilled', '未计费']
])

function callState(call: SaaSModelCallUsage) {
  const billing = billingLabels.get(call.billing_state)
  if (call.billing_state === 'denied' || call.state === 'denied') {
    return '预算拒绝'
  }
  if (call.state === 'success') {
    return billing ?? '已完成'
  }
  const status = { interrupted: '已中断', running: '处理中', failed: '调用失败' }[call.state]
  return billing ? [status, billing].join(' · ') : status
}

function taskUsage(calls: SaaSModelCallUsage[], scale: number) {
  const parts: string[] = []
  const tokens = calls.map(call => call.usage.total_tokens).filter(value => value != null)
  const charges = calls.map(call => call.charged_units).filter(value => value != null)
  if (tokens.length) {
    const total = tokens.reduce((sum, value) => sum + value, 0)
    parts.push((tokens.length === calls.length ? '' : '已知 ') + total.toLocaleString('zh-CN') + ' Token')
  }
  if (charges.length) {
    const total = charges.reduce((sum, value) => sum + value, 0)
    parts.push((charges.length === calls.length ? '' : '已扣 ') + points(total, scale) + ' 积分')
  }
  if (calls.some(call => call.billing_state === 'unknown')) {
    parts.push('用量待确认')
  }
  if (calls.some(call => call.billing_state === 'reserved')) {
    parts.push('有在途预占')
  }
  if (calls.some(call => call.billing_state === 'denied')) {
    parts.push('预算拒绝')
  }
  return parts.join(' · ') || callState(calls[0])
}

function callsByTask(calls: SaaSModelCallUsage[]) {
  const tasks = new Map<string, SaaSModelCallUsage[]>()
  for (const call of calls) {
    const list = tasks.get(call.task_id) ?? []
    list.push(call)
    tasks.set(call.task_id, list)
  }
  return [...tasks.entries()]
}

function BillingNotices({
  snapshot,
  state,
  refreshWorkspace,
  retry
}: {
  snapshot: SaaSSpaceSnapshot | null | undefined
  state: LoadState
  refreshWorkspace: () => void
  retry: () => void
}) {
  return (
    <>
      {snapshot?.issue && (
        <p className="text-sm text-muted-foreground" role="status">
          空间状态已变化，请重新选择工作空间后查看账单。
        </p>
      )}
      {state.error === 'workspace' && (
        <div className="flex flex-wrap items-center gap-2 text-sm" role="alert">
          <span>当前工作空间已变化，请刷新后查看账单。</span>
          <Button onClick={refreshWorkspace} size="inline" variant="textStrong">
            刷新工作空间
          </Button>
        </div>
      )}
      {!snapshot && (
        <p className="text-sm text-muted-foreground" role="status">
          正在读取工作空间余额…
        </p>
      )}
      {state.error === 'unavailable' && (
        <div className="flex flex-wrap items-center gap-2 text-sm" role="alert">
          <span>余额暂时无法读取，请检查账号连接后重试。</span>
          <Button onClick={retry} size="inline" variant="textStrong">
            重试
          </Button>
        </div>
      )}
      {state.loading && snapshot && (
        <p className="text-sm text-muted-foreground" role="status">
          正在读取积分和近期模型调用…
        </p>
      )}
    </>
  )
}

export function SaaSBillingSettings({ controller }: { controller: Controller }) {
  const { phase } = useStore(controller.state)
  const { snapshot } = useStore(controller.spaceState)
  const scopeKey = snapshot ? JSON.stringify([snapshot.context.user_id, snapshot.selection]) : ''
  const [reloadKey, setReloadKey] = useState(0)
  const [loaded, setState] = useState<LoadState>(empty)
  // Hide the previous payer's numbers on the very render that changes the label.
  const state = loaded.scope === scopeKey && !snapshot?.issue ? loaded : empty

  useEffect(() => {
    if (phase !== 'signed-in' || !snapshot || snapshot.issue) {
      setState(empty)
      return
    }
    let active = true
    setState({ ...empty, scope: scopeKey, loading: true })
    void controller.billing().then(
      data => {
        if (!active) {
          return
        }
        // The shared main process may have switched workspaces in another window.
        const { selection, context } = snapshot
        const tenant = selection.kind === 'enterprise' ? selection.tenant_id : null
        if (data.userId !== context.user_id || data.tenantId !== tenant || data.balance.space !== selection.kind) {
          setState({ ...empty, scope: scopeKey, error: 'workspace' })
          return
        }
        setState({ ...empty, scope: scopeKey, data })
      },
      () => {
        if (active) {
          setState({ ...empty, scope: scopeKey, error: 'unavailable' })
        }
      }
    )
    return () => {
      active = false
    }
  }, [controller, phase, scopeKey, reloadKey, snapshot])

  const groups = useMemo(() => callsByTask(state.data?.calls.items ?? []), [state.data])
  if (phase !== 'signed-in') {
    return null
  }

  const selection = snapshot?.selection
  const membership =
    selection?.kind === 'enterprise'
      ? snapshot?.context.memberships.find(item => item.membership_id === selection.membership_id)
      : undefined
  const scale = state.data?.balance.points_per_credit ?? 10_000
  const balance = state.data?.balance

  async function refreshWorkspace() {
    await controller.readSpace()
    // A changed snapshot triggers its own load. Retry explicitly if the store reused it.
    if (controller.spaceState.get().snapshot === snapshot) {
      setReloadKey(value => value + 1)
    }
  }

  return (
    <section aria-label="积分与模型用量" className="mt-6 space-y-3 border-t pt-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">积分与模型用量</h3>
          <p className="mt-1 text-xs text-muted-foreground">
            {membership ? `${membership.tenant_name} · 企业共享池` : '个人空间'}，仅展示当前账号发起的调用。
          </p>
        </div>
        <Button
          disabled={state.loading || !snapshot || Boolean(snapshot.issue) || state.error === 'workspace'}
          onClick={() => setReloadKey(value => value + 1)}
          size="sm"
          variant="outline"
        >
          {state.loading ? '正在更新…' : '刷新用量'}
        </Button>
      </div>

      <BillingNotices
        refreshWorkspace={() => void refreshWorkspace()}
        retry={() => setReloadKey(value => value + 1)}
        snapshot={snapshot}
        state={state}
      />

      {balance && (
        <div className="grid gap-2 sm:grid-cols-3">
          {[
            ['账户余额', balance.balance_units],
            ['当前可用', balance.available_units],
            ['在途预占', balance.reserved_units]
          ].map(([label, value]) => (
            <div className="rounded-md border bg-card px-3 py-2.5" key={label}>
              <p className="text-xs text-muted-foreground">{label}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums">{points(value as number, scale)}</p>
              <p className="text-[0.68rem] text-muted-foreground">积分</p>
            </div>
          ))}
        </div>
      )}

      {state.data && (
        <>
          {(selection?.kind === 'personal' || membership?.permissions.includes('tenant.purchase')) && (
            <SaaSPurchasePanel
              controller={controller}
              data={state.data}
              key={scopeKey}
              update={next =>
                setState(previous => (previous.data === state.data ? { ...previous, data: next } : previous))
              }
            />
          )}
          <div className="space-y-2">
            <h4 className="text-xs font-semibold tracking-wide text-muted-foreground">按任务汇总 · 最近 50 次调用</h4>
            {groups.length === 0 ? (
              <p className="rounded-md border px-3 py-4 text-sm text-muted-foreground">当前空间还没有模型调用记录。</p>
            ) : (
              groups.map(([task, calls]) => {
                return (
                  <details className="rounded-md border bg-card" key={task}>
                    <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-x-4 gap-y-1 px-3 py-2.5">
                      <span className="text-sm font-medium">
                        任务 {task.slice(0, 8)} · {calls.length} 次调用
                      </span>
                      <span className="text-xs text-muted-foreground">{taskUsage(calls, scale)}</span>
                    </summary>
                    <div className="divide-y border-t px-3">
                      {calls.map(call => (
                        <div className="grid gap-1 py-2 text-xs sm:grid-cols-[minmax(0,1fr)_auto]" key={call.id}>
                          <div className="min-w-0">
                            <p className="truncate font-medium">
                              {call.model}{' '}
                              <span className="font-normal text-muted-foreground">· {callState(call)}</span>
                            </p>
                            <p className="mt-0.5 text-muted-foreground">
                              {time(call.started_at)} · 输入 {call.usage.prompt_tokens?.toLocaleString('zh-CN') ?? '—'}{' '}
                              / 输出 {call.usage.completion_tokens?.toLocaleString('zh-CN') ?? '—'} Token
                              {call.first_byte_ms == null
                                ? ''
                                : ` · 首字节 ${call.first_byte_ms.toLocaleString('zh-CN')} ms`}
                              {call.duration_ms == null
                                ? ''
                                : ` · 总耗时 ${call.duration_ms.toLocaleString('zh-CN')} ms`}
                            </p>
                            {call.error && <p className="mt-0.5 text-destructive">{call.error}</p>}
                          </div>
                          <span className="tabular-nums text-muted-foreground">
                            {call.charged_units === null ? '—' : `${points(call.charged_units, scale)} 积分`}
                          </span>
                        </div>
                      ))}
                    </div>
                  </details>
                )
              })
            )}
          </div>

          <div className="space-y-2">
            <h4 className="text-xs font-semibold tracking-wide text-muted-foreground">账户流水 · 最近 10 笔</h4>
            {state.data.entries.items.length === 0 ? (
              <p className="rounded-md border px-3 py-3 text-sm text-muted-foreground">暂无积分流水。</p>
            ) : (
              <div className="divide-y rounded-md border bg-card px-3">
                {state.data.entries.items.map(entry => (
                  <div className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs" key={entry.id}>
                    <div>
                      <p className="font-medium">
                        {{ grant: '积分入账', reversal: '积分冲正', spend: '模型消费' }[entry.entry_type]}
                      </p>
                      <p className="mt-0.5 text-muted-foreground">
                        {time(entry.created_at)} · {entry.source_type}
                      </p>
                    </div>
                    <span className="tabular-nums">
                      {entry.amount_units < 0 ? '−' : '+'}
                      {points(Math.abs(entry.amount_units), scale)} 积分
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </section>
  )
}
