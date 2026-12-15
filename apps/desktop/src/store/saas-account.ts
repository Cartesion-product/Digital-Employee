import { atom } from 'nanostores'

import type { SaaSAccount, SaaSAccountBridge } from '../../electron/saas-account-types'

type AccountPhase = 'reading' | 'signed-out' | 'waiting' | 'signed-in' | 'reauthorize' | 'unavailable' | 'signing-out'
type AccountNotice = 'cancelled' | 'failed' | 'offline' | 'local-only' | null

interface AccountState {
  phase: AccountPhase
  account: SaaSAccount | null
  notice: AccountNotice
}

export function createSaaSAccountStore(bridge: SaaSAccountBridge) {
  const state = atom<AccountState>({ phase: 'reading', account: null, notice: null })
  let pending: Promise<void> | undefined

  const reconcile = (phase: AccountPhase, notice: AccountNotice = null) => {
    state.set({ ...state.get(), phase, notice })
  }

  function run(action: () => Promise<void>) {
    if (pending) {
      return pending
    }

    pending = action().finally(() => {
      pending = undefined
    })

    return pending
  }

  function read(initial = false) {
    return run(async () => {
      const previous = state.get()
      if (initial) {
        reconcile('reading')
      }
      try {
        const session = await bridge.session()
        const account = session.account
        state.set({
          phase: account ? 'signed-in' : session.needsAuthorization ? 'reauthorize' : 'signed-out',
          account,
          notice: account ? null : previous.notice
        })
      } catch {
        reconcile('unavailable', 'offline')
      }
    })
  }

  function signIn(): Promise<void> {
    if (pending && state.get().phase !== 'waiting') {
      return pending.then(() => (state.get().account ? undefined : signIn()))
    }
    return run(async () => {
      const previous = state.get()
      reconcile('waiting')

      try {
        const account = await bridge.signIn()
        state.set({ phase: 'signed-in', account, notice: null })
      } catch (error) {
        const message = error instanceof Error ? error.message : ''
        if (message.includes('saas_account_unavailable')) {
          reconcile('unavailable', 'offline')
        } else {
          const fallback = previous.phase === 'reauthorize' ? 'reauthorize' : 'signed-out'
          reconcile(fallback, message.includes('saas_account_cancelled') ? 'cancelled' : 'failed')
        }
      }
    })
  }

  async function cancel() {
    if (state.get().phase === 'waiting') {
      await bridge.cancel()
    }
  }

  function signOut(localOnly = false): Promise<void> {
    if (pending && state.get().phase !== 'signing-out' && state.get().phase !== 'waiting') {
      return pending.then(() => signOut(localOnly))
    }
    return run(async () => {
      reconcile('signing-out')
      try {
        const result = await bridge.signOut(localOnly)
        state.set({ phase: 'signed-out', account: null, notice: result.revoked ? null : 'local-only' })
      } catch {
        reconcile('unavailable', 'offline')
      }
    })
  }

  return { state, read, signIn, cancel, signOut }
}

let controller: ReturnType<typeof createSaaSAccountStore> | undefined

export function saasAccountController() {
  const bridge = window.hermesDesktop?.saasAccount
  if (!bridge || bridge.enabled !== true) {
    return
  }

  return (controller ??= createSaaSAccountStore(bridge))
}

export function productSaaSAccountEnabled(): boolean {
  return typeof window !== 'undefined' && window.hermesDesktop?.saasAccount?.enabled === true
}
