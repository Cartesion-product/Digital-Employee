import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'

import type { SaaSAccount } from '../../../electron/saas-account-types'

export function SaaSAccountSettings() {
  const bridge = window.hermesDesktop?.saasAccount
  const [account, setAccount] = useState<SaaSAccount | null>(null)
  const [busy, setBusy] = useState<'load' | 'login' | 'logout' | null>('load')
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    if (!bridge) {
      return
    }
    let active = true
    void bridge
      .account()
      .then(
        value => {
          if (active) {
            setAccount(value)
          }
        },
        () => {
          if (active) {
            setError('暂时无法读取账号，请确认 SaaS 服务已启动。')
          }
        }
      )
      .finally(() => {
        if (active) {
          setBusy(null)
        }
      })
    return () => {
      active = false
    }
  }, [bridge, retry])

  if (!bridge) {
    return null
  }

  const act = async (action: 'login' | 'logout') => {
    setError('')
    setBusy(action)
    try {
      if (action === 'login') {
        setAccount(await bridge.signIn())
      } else {
        await bridge.signOut()
        setAccount(null)
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : ''
      if (message.includes('saas_account_cancelled')) {
        setError('已取消登录。你可以重新发起授权。')
      } else if (message.includes('saas_account_unavailable')) {
        setError('账号服务暂不可用，请检查网络或服务地址后重试。')
      } else {
        setError(action === 'login' ? '登录未完成。请返回浏览器检查授权，或重新登录。' : '退出失败，请重试。')
      }
    } finally {
      setBusy(null)
    }
  }

  return (
    <section aria-label="数字员工账号" className="mb-6 space-y-3">
      <h2 className="text-base font-semibold">数字员工账号</h2>
      <p className="text-sm text-muted-foreground">
        {account?.email ?? (busy === 'load' ? '正在读取账号…' : '登录后可使用个人空间。')}
      </p>
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button disabled={busy !== null} onClick={() => void act(account ? 'logout' : 'login')}>
          {account ? '退出数字员工账号' : '在浏览器中登录'}
        </Button>
        {busy === 'login' && (
          <Button onClick={() => void bridge.cancel()} variant="outline">
            取消
          </Button>
        )}
        {error && !busy && (
          <Button
            onClick={() => {
              setError('')
              setBusy('load')
              setRetry(value => value + 1)
            }}
            variant="outline"
          >
            重试读取
          </Button>
        )}
      </div>
    </section>
  )
}
