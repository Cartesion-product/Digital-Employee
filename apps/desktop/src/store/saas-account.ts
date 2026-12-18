import { atom } from 'nanostores'

import type {
  SaaSAccount,
  SaaSAccountBridge,
  SaaSPurchaseInput,
  SaaSSpaceSelection,
  SaaSSpaceSnapshot,
  SaaSWorkspace
} from '../../electron/saas-account-types'

import { createCatalogStore } from './saas-catalog'
import { $saasProfileScope } from './saas-profile-scope'

type AccountPhase = 'reading' | 'signed-out' | 'waiting' | 'signed-in' | 'reauthorize' | 'unavailable' | 'signing-out'
type AccountNotice = 'cancelled' | 'failed' | 'offline' | 'local-only' | 'workspace-failed' | null

interface AccountState {
  phase: AccountPhase
  account: SaaSAccount | null
  notice: AccountNotice
  workspace?: SaaSWorkspace
}

interface SpaceState {
  snapshot: SaaSSpaceSnapshot | null
  busy: boolean
  error: 'offline' | 'last-admin' | 'operation-failed' | null
}

export function createSaaSAccountStore(bridge: SaaSAccountBridge) {
  const state = atom<AccountState>({ phase: 'reading', account: null, notice: null })
  const spaceState = atom<SpaceState>({ snapshot: null, busy: false, error: null })
  const catalog = createCatalogStore(bridge)
  spaceState.listen((current, previous) => {
    const selected = current.snapshot?.selection
    if (
      current.busy ||
      current.error ||
      !current.snapshot ||
      selected?.kind !== 'enterprise' ||
      JSON.stringify(selected) !== JSON.stringify(previous?.snapshot?.selection) ||
      current.snapshot.context.user_id !== previous?.snapshot?.context.user_id
    ) {
      catalog.reset()
    }
  })
  let pending: Promise<void> | undefined
  let opening: Promise<void> | undefined
  let spaceRevision = 0
  let loadSpace: Promise<void> | undefined
  let changeSpace: Promise<void> | undefined

  const eligible = () => {
    const current = state.get()
    return current.phase === 'signed-in' && current.workspace === 'ready' ? current.account : null
  }

  async function runSpace(action: () => Promise<SaaSSpaceSnapshot>, write: boolean) {
    const account = eligible()
    if (!account) {
      return
    }
    const revision = ++spaceRevision
    spaceState.set({ ...spaceState.get(), busy: write, error: null })
    try {
      const snapshot = await action()
      if (revision !== spaceRevision) {
        return
      }
      if (
        snapshot.context.user_id === account.id &&
        snapshot.context.personal_workspace_id === account.personal_workspace_id
      ) {
        spaceState.set({ snapshot, busy: false, error: null })
      } else {
        spaceState.set({ snapshot: null, busy: false, error: 'offline' })
      }
    } catch (error) {
      if (revision === spaceRevision) {
        spaceState.set({
          snapshot: write ? spaceState.get().snapshot : null,
          busy: false,
          error: write ? (String(error).includes('last_tenant_admin') ? 'last-admin' : 'operation-failed') : 'offline'
        })
      }
    }
  }

  function readSpace() {
    if (changeSpace) {
      return changeSpace
    }
    if (!loadSpace) {
      const operation = runSpace(bridge.space, false)
      loadSpace = operation
      void operation.finally(() => {
        if (loadSpace === operation) {
          loadSpace = undefined
        }
      })
    }
    return loadSpace
  }

  function writeSpace(action: () => Promise<SaaSSpaceSnapshot>) {
    if (!changeSpace) {
      const operation = runSpace(action, true)
      changeSpace = operation
      void operation.finally(() => {
        if (changeSpace === operation) {
          changeSpace = undefined
        }
      })
    }
    return changeSpace
  }

  state.listen((current, previous) => {
    if (!eligible() || current.account?.id !== previous?.account?.id) {
      spaceRevision++
      loadSpace = undefined
      changeSpace = undefined
      spaceState.set({ snapshot: null, busy: false, error: null })
    }
    if (
      eligible() &&
      (current.account?.id !== previous?.account?.id ||
        previous?.workspace !== 'ready' ||
        previous?.phase !== 'signed-in')
    ) {
      void readSpace()
    }
  })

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
          phase: session.offline
            ? 'unavailable'
            : account
              ? 'signed-in'
              : session.needsAuthorization
                ? 'reauthorize'
                : 'signed-out',
          ...(session.workspace ? { workspace: session.workspace } : {}),
          account,
          notice: session.offline ? 'offline' : account ? null : previous.notice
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
        await bridge.signIn()
        const session = await bridge.session()
        state.set({
          phase: session.offline ? 'unavailable' : session.account ? 'signed-in' : 'reauthorize',
          account: session.account,
          ...(session.workspace ? { workspace: session.workspace } : {}),
          notice: session.offline ? 'offline' : null
        })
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

  function openWorkspace(decision?: 'adopt' | 'separate' | 'guest') {
    opening ??= (pending ?? Promise.resolve())
      .then(() =>
        run(async () => {
          try {
            await bridge.openWorkspace(decision)
            if (decision === 'separate') {
              state.set({ ...state.get(), workspace: 'ready', notice: null })
            }
          } catch {
            state.set({ ...state.get(), notice: 'workspace-failed' })
          }
        })
      )
      .finally(() => {
        opening = undefined
      })
    return opening
  }

  return {
    state,
    read,
    signIn,
    cancel,
    signOut,
    openWorkspace,
    spaceState,
    catalog,
    readSpace,
    selectSpace: (selection: SaaSSpaceSelection) => writeSpace(() => bridge.selectSpace(selection)),
    leaveEnterprise: () => writeSpace(bridge.leaveEnterprise),
    context: () => bridge.context(),
    billing: () => (bridge.billing ? bridge.billing() : Promise.reject(new Error('SaaS billing is unavailable'))),
    purchase: (input: SaaSPurchaseInput) =>
      bridge.purchase ? bridge.purchase(input) : Promise.reject(new Error('SaaS purchases are unavailable')),
    openJoin: () => bridge.openJoin(),
    openEnterprise: () => bridge.openEnterprise()
  }
}

let controller: ReturnType<typeof createSaaSAccountStore> | undefined

export function saasAccountController() {
  const bridge = typeof window === 'undefined' ? undefined : window.hermesDesktop?.saasAccount
  if (!bridge || bridge.enabled !== true) {
    return
  }

  if (!controller) {
    controller = createSaaSAccountStore(bridge)
    controller.spaceState.subscribe(({ snapshot }) => $saasProfileScope.set(snapshot?.profile_prefix ?? null))
  }
  return controller
}

export { productSaaSAccountEnabled } from '@/lib/saas-brand'
