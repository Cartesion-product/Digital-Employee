import '../../../../../saas/api/saas_api/auth/flight.css'

import { useStore } from '@nanostores/react'
import { type ReactNode, useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { ArrowUpRight } from '@/lib/icons'
import { zerothLogo, zerothName } from '@/lib/saas-brand'
import { saasAccountController } from '@/store/saas-account'

import flight from '../../../../../saas/api/saas_api/auth/flight.svg?no-inline'
import plume from '../../../../../saas/api/saas_api/auth/flight.webp'

import { SaaSBillingSettings } from './saas-billing'
import { SaaSSpaceSettings } from './saas-space-settings'

const notices = {
  cancelled: '已取消登录。你可以重新发起授权。',
  failed: '登录未完成。请检查授权后重试。',
  offline: '账号服务暂不可用，请检查网络或服务地址后重试。',
  'local-only': '已退出本机。服务端会话尚未撤销。',
  'workspace-failed': '无法打开工作区，请检查账号连接后重试。'
}

type Controller = NonNullable<ReturnType<typeof saasAccountController>>

function AccountControls({ controller, startup = false }: { controller: Controller; startup?: boolean }) {
  const { phase, account, notice } = useStore(controller.state)

  const busy = phase === 'reading' || phase === 'waiting' || phase === 'signing-out'

  return (
    <section aria-label="数字员工账号" className="space-y-3">
      {startup ? (
        <h1 className="text-2xl font-semibold tracking-tight">
          {account ? '打开工作空间' : phase === 'waiting' ? '等待浏览器授权' : '登录工作空间'}
        </h1>
      ) : (
        <h2 className="text-sm font-semibold">登录账号</h2>
      )}
      <p aria-live="polite" className="text-sm text-muted-foreground">
        {account?.email ??
          {
            reading: '正在读取账号…',
            waiting: '请在系统浏览器中完成授权。',
            reauthorize: '登录已过期，请重新授权。',
            'signing-out': '正在退出…',
            'signed-out': startup ? '在浏览器中登录或注册，授权后自动进入工作空间。' : '登录后可使用个人空间。',
            'signed-in': '已登录。',
            unavailable: '暂时无法连接账号服务。'
          }[phase]}
      </p>
      {notice && (
        <p className="text-sm text-muted-foreground" role="status">
          {notices[notice]}
        </p>
      )}
      <div className={startup ? 'grid gap-3 pt-4' : 'flex flex-wrap gap-2'}>
        {phase === 'waiting' && (
          <Button onClick={() => void controller.cancel()} variant="outline">
            取消授权
          </Button>
        )}
        {!busy && !account && phase !== 'unavailable' && (
          <Button onClick={() => void controller.signIn()} size={startup ? 'touch' : 'default'}>
            {phase === 'reauthorize' ? '重新授权' : '在浏览器中登录'}
            {startup && <ArrowUpRight aria-hidden />}
          </Button>
        )}
        {!busy && account && (
          <Button onClick={() => void controller.signOut()} size="sm" variant="outline">
            退出数字员工账号
          </Button>
        )}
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

export function SaaSAccountSettings({ onClose }: { onClose?: () => void }) {
  const controller = saasAccountController()
  return controller ? <AccountSettings controller={controller} onClose={onClose} /> : null
}

function AccountSettings({ controller, onClose }: { controller: Controller; onClose?: () => void }) {
  const { phase, account, workspace } = useStore(controller.state)

  return (
    <>
      <AccountControls controller={controller} />
      {phase === 'signed-in' && account && workspace === 'ready' && (
        <>
          <SaaSSpaceSettings controller={controller} key={account.id} onClose={onClose} />
          <SaaSBillingSettings controller={controller} />
        </>
      )}
    </>
  )
}

export function SaaSAccountStartup({ children }: { children: ReactNode }) {
  const controller = saasAccountController()
  return controller ? <Startup controller={controller}>{children}</Startup> : children
}

function Startup({ controller, children }: { controller: Controller; children: ReactNode }) {
  // Keep the entry gate subscribed with a plain React state bridge as well as
  // the account controls. This avoids a renderer startup race where the
  // external-store subscription can miss the first IPC-backed session update.
  const [accountState, setAccountState] = useState(() => controller.state.get())
  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const unsubscribe = controller.state.subscribe(value => {
      if (timer) {clearTimeout(timer)}
      timer = setTimeout(() => {
        if (active) {setAccountState(value)}
      }, 0)
    })
    return () => {
      active = false
      if (timer) {clearTimeout(timer)}
      unsubscribe()
    }
  }, [controller])
  const { phase, account, notice, workspace } = accountState
  useEffect(() => {
    const refresh = () => {
      void controller.read().then(() => controller.readSpace())
    }
    refresh()
    window.addEventListener('focus', refresh)
    const timer = window.setInterval(refresh, 60_000)
    return () => {
      window.removeEventListener('focus', refresh)
      window.clearInterval(timer)
    }
  }, [controller])

  useEffect(() => {
    if (phase === 'signed-in' && workspace === 'restart-required' && notice !== 'workspace-failed') {
      void controller.openWorkspace()
    }
  }, [controller, notice, phase, workspace])

  if (account && (!workspace || workspace === 'ready')) {
    return children
  }

  return (
    <main className="zeroth-entry h-screen overflow-auto">
      <div className="fixed inset-x-0 top-0 z-10 h-9 [-webkit-app-region:drag]" />
      <div className="signature">
        <img alt="" src={zerothLogo + '#light'} />
        {zerothName}
      </div>
      <div aria-hidden className="flight">
        <div className="plume">
          <img alt="" src={plume} />
          <img alt="" src={flight} />
        </div>
      </div>
      <div aria-hidden className="edition">
        DIGITAL WORKSPACE
      </div>
      <div className="access space-y-6">
        <AccountControls controller={controller} startup />
        {account &&
          workspace === 'restart-required' &&
          (notice === 'workspace-failed' ? (
            <Button onClick={() => void controller.openWorkspace()}>重试打开工作区</Button>
          ) : (
            <p className="text-sm text-muted-foreground" role="status">
              正在打开工作区…
            </p>
          ))}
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
      </div>
    </main>
  )
}
