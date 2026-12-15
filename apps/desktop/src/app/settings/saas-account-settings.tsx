import { useStore } from '@nanostores/react'
import { type ReactNode, useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { saasAccountController } from '@/store/saas-account'

import type { SaaSAccountContext } from '../../../electron/saas-account-types'

const notices = {
  cancelled: '已取消登录。你可以重新发起授权。',
  failed: '登录未完成。请检查授权后重试。',
  offline: '账号服务暂不可用，请检查网络或服务地址后重试。',
  'local-only': '已退出本机。服务端会话尚未撤销。',
  'workspace-failed': '无法打开工作区，请检查账号连接后重试。'
}

type Controller = NonNullable<ReturnType<typeof saasAccountController>>

function AccountControls({ controller }: { controller: Controller }) {
  const { phase, account, notice } = useStore(controller.state)

  const busy = phase === 'reading' || phase === 'waiting' || phase === 'signing-out'

  return (
    <section aria-label="数字员工账号" className="space-y-3">
      <h2 className="text-base font-semibold">数字员工账号</h2>
      <p aria-live="polite" className="text-sm text-muted-foreground">
        {account?.email ??
          {
            reading: '正在读取账号…',
            waiting: '请在系统浏览器中完成授权。',
            reauthorize: '登录已过期，请重新授权。',
            'signing-out': '正在退出…',
            'signed-out': '登录后可使用个人空间。',
            'signed-in': '已登录。',
            unavailable: '暂时无法连接账号服务。'
          }[phase]}
      </p>
      {notice && (
        <p className="text-sm text-muted-foreground" role="status">
          {notices[notice]}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {phase === 'waiting' && (
          <Button onClick={() => void controller.cancel()} variant="outline">
            取消授权
          </Button>
        )}
        {!busy && !account && phase !== 'unavailable' && (
          <Button onClick={() => void controller.signIn()}>
            {phase === 'reauthorize' ? '重新授权' : '在浏览器中登录'}
          </Button>
        )}
        {!busy && account && <Button onClick={() => void controller.signOut()}>退出数字员工账号</Button>}
        {phase === 'unavailable' && (
          <>
            <Button onClick={() => void controller.read(true)} variant="outline">
              重试连接
            </Button>
            <Button onClick={() => void controller.signOut(true)} variant="outline">
              仅退出本机
            </Button>
          </>
        )}
      </div>
    </section>
  )
}

export function SaaSAccountSettings() {
  const controller = saasAccountController()
  return controller ? <AccountSettings controller={controller} /> : null
}

function AccountSettings({ controller }: { controller: Controller }) {
  const { phase, account, workspace } = useStore(controller.state)

  return (
    <>
      <AccountControls controller={controller} />
      {phase === 'signed-in' && account && workspace === 'ready' && (
        <AccountSpaces controller={controller} key={account.id} />
      )}
    </>
  )
}

function AccountSpaces({ controller }: { controller: Controller }) {
  const [context, setContext] = useState<SaaSAccountContext | 'unavailable' | null>(null)
  const [joinError, setJoinError] = useState(false)
  useEffect(() => {
    let cancelled = false
    let request = 0
    const load = async () => {
      const attempt = ++request
      const result = await controller.context().catch(() => 'unavailable' as const)
      if (!cancelled && attempt === request) {
        setContext(result)
      }
    }
    void load()
    window.addEventListener('focus', load)
    return () => {
      cancelled = true
      window.removeEventListener('focus', load)
    }
  }, [controller])

  return (
    <section aria-label="工作空间" className="mt-4 space-y-2">
      <h3 className="text-sm font-semibold">工作空间</h3>
      <p className="text-sm">个人空间</p>
      {context === 'unavailable' ? (
        <p className="text-sm text-muted-foreground" role="status">暂时无法读取企业空间。</p>
      ) : (
        context?.memberships.map(membership => (
          <div key={membership.membership_id}>
            <p className="text-sm">
              {membership.tenant_name} · {membership.role === 'admin' ? '企业管理员' : '员工'}
              {membership.status === 'suspended' && ' · 已停用'}
            </p>
            {membership.departments.length > 0 && (
              <p className="text-sm text-muted-foreground">
                {membership.departments.map(department => department.name).join('、')}
              </p>
            )}
            {membership.permissions.includes('tenant.departments.manage') && (
              <Button
                onClick={() => {
                  setJoinError(false)
                  void controller.openEnterprise().catch(() => setJoinError(true))
                }}
                variant="outline"
              >
                企业管理
              </Button>
            )}
          </div>
        ))
      )}
      <Button
        onClick={() => {
          setJoinError(false)
          void controller.openJoin().catch(() => setJoinError(true))
        }}
        variant="outline"
      >
        接受企业邀请
      </Button>
      {joinError && <p className="text-sm text-muted-foreground" role="status">无法打开企业页面，请重试。</p>}
    </section>
  )
}

export function SaaSAccountStartup({ children }: { children: ReactNode }) {
  const controller = saasAccountController()
  return controller ? <Startup controller={controller}>{children}</Startup> : children
}

function Startup({ controller, children }: { controller: Controller; children: ReactNode }) {
  const { phase, account, workspace } = useStore(controller.state)
  const [continueLocal, setContinueLocal] = useState(false)
  useEffect(() => {
    const refresh = () => {
      void controller.read()
    }
    refresh()
    window.addEventListener('focus', refresh)
    const timer = window.setInterval(refresh, 60_000)
    return () => {
      window.removeEventListener('focus', refresh)
      window.clearInterval(timer)
    }
  }, [controller])

  if ((account && (!workspace || workspace === 'ready')) || (!account && continueLocal && phase === 'signed-out')) {
    return children
  }

  return (
    <main className="grid min-h-screen place-items-center p-8">
      <div className="w-full max-w-sm space-y-6">
        <AccountControls controller={controller} />
        {account && workspace === 'restart-required' && (
          <Button onClick={() => void controller.openWorkspace()}>打开个人工作区</Button>
        )}
        {account && workspace === 'legacy-available' && (
          <section className="space-y-3">
            <h2 className="font-semibold">关联本机已有 Profile</h2>
            <p className="text-sm text-muted-foreground">
              确认后，此账号将在本机使用旧 Profile、会话和记忆。你也可以保留旧数据，单独开始。
            </p>
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => void controller.openWorkspace('adopt')}>关联并重新打开</Button>
              <Button onClick={() => void controller.openWorkspace('separate')} variant="outline">
                暂不关联
              </Button>
            </div>
          </section>
        )}
        {phase === 'signed-out' && (
          <Button
            onClick={() =>
              void controller.openWorkspace('guest').then(() => {
                if (controller.state.get().notice !== 'workspace-failed') {
                  setContinueLocal(true)
                }
              })
            }
            variant="outline"
          >
            继续使用本机功能
          </Button>
        )}
      </div>
    </main>
  )
}
