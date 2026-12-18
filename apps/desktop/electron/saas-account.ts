import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'

import { app, ipcMain, safeStorage, shell } from 'electron'

import { writeSecretFileAtomic } from './hardening'
import { generatePkcePair, generateState, NativeLoginCancelledError, parseLoopbackCallback } from './native-oauth'
import type {
  SaaSAccount,
  SaaSAccountContext,
  SaaSBillingOverview,
  SaaSConnectorAction,
  SaaSSession,
  SaaSSessionTask,
  SaaSSpaceSelection,
  SaaSSpaceSnapshot,
  SaaSStartedTask,
  SaaSTaskOwner
} from './saas-account-types'
import { createReleaseCatalog } from './saas-catalog'
import { installedConnectorPath, runConnectorAction } from './saas-connector'
import { startModelBridge, taskKey } from './saas-model'
import { purchaseOrder, readPurchases } from './saas-purchases'
import { createSaaSSpaceController, createSaaSSpaceStorage, selectionFrom } from './saas-spaces'
import { type createSaaSWorkspaceStorage, saasWorkspaceKey } from './saas-workspace'

interface Tokens {
  access_token: string
  refresh_token: string
}

class ResponseError extends Error {
  constructor(
    readonly status: number,
    code?: string
  ) {
    super(code || 'Hermes account service returned an error')
  }
}

export function saasAccountEnabled(): boolean {
  return Boolean(process.env.HERMES_SAAS_ORIGIN || process.env.HERMES_DESKTOP_DEV_SERVER)
}

let storageRoot: string
let workspace: ReturnType<typeof createSaaSWorkspaceStorage> | null = null
let workspaceAccess = false

export function assertSaaSWorkspaceAccess() {
  if (workspace && !workspaceAccess) {
    throw new Error('Open your SaaS workspace before connecting')
  }
}

function origin() {
  const url = new URL(process.env.HERMES_SAAS_ORIGIN || 'http://127.0.0.1:8010')
  if (
    (url.protocol !== 'https:' && !(url.protocol === 'http:' && url.hostname === '127.0.0.1')) ||
    url.username ||
    url.password ||
    url.pathname !== '/' ||
    url.search ||
    url.hash
  ) {
    throw new Error('Invalid Hermes account service address')
  }
  return url.origin
}

async function requestResponse(route: string, init?: RequestInit, timeout = 10_000): Promise<Response> {
  const url = origin() + route
  let response: Response
  try {
    response = await fetch(url, {
      ...init,
      redirect: 'error',
      signal: init?.signal ? AbortSignal.any([init.signal, AbortSignal.timeout(timeout)]) : AbortSignal.timeout(timeout)
    })
  } catch {
    throw new Error('saas_account_unavailable')
  }
  if (response.status >= 500) {
    throw new Error('saas_account_unavailable')
  }
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { error?: { code?: unknown } } | null
    const code = body?.error?.code
    throw new ResponseError(response.status, typeof code === 'string' && /^[a-z0-9_]+$/.test(code) ? code : undefined)
  }
  return response
}

async function request<T>(route: string, init?: RequestInit): Promise<T> {
  const response = await requestResponse(route, init)
  return (response.status === 204 ? undefined : await response.json()) as T
}

function tokenRequest(route: string, body: object) {
  return request<Tokens>(route, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  })
}

function storagePath() {
  return path.join(storageRoot, 'saas-account.enc')
}

function assertStorage() {
  if (!safeStorage.isEncryptionAvailable() || safeStorage.getSelectedStorageBackend?.() === 'basic_text') {
    throw new Error('Secure account storage is unavailable')
  }
}

function readTokens(): { tokens: Tokens; account?: SaaSAccount } | null {
  let content: Buffer
  try {
    content = readFileSync(storagePath())
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return null
    }
    throw error
  }
  assertStorage()
  const saved = JSON.parse(safeStorage.decryptString(content))
  return saved.origin === origin() ? saved : null
}

function saveTokens(tokens: Tokens, account?: SaaSAccount) {
  assertStorage()
  const file = storagePath()
  const encrypted = safeStorage.encryptString(JSON.stringify({ origin: origin(), tokens, account }))
  writeSecretFileAtomic(file, encrypted)
}

function bearer(tokens: Tokens) {
  return { Authorization: 'Bearer ' + tokens.access_token }
}

let refresh: Promise<SaaSSession> | undefined
let signingOut: Promise<{ revoked: boolean }> | undefined
function accountSession(account: SaaSAccount, offline = false): SaaSSession {
  const key = saasWorkspaceKey(origin(), account)
  const view = workspace?.inspect(key)
  workspaceAccess = view === 'ready'
  return { account, needsAuthorization: false, workspace: view, offline }
}

async function currentSession(): Promise<SaaSSession> {
  const saved = readTokens()
  if (!saved) {
    return { account: null, needsAuthorization: false }
  }
  let { tokens } = saved
  try {
    let account: SaaSAccount
    try {
      account = await request<SaaSAccount>('/auth/me', { headers: bearer(tokens) })
    } catch (error) {
      if (!(error instanceof ResponseError) || error.status !== 401) {
        throw error
      }
      tokens = await tokenRequest('/auth/refresh', { refresh_token: tokens.refresh_token })
      saveTokens(tokens, saved.account)
      account = await request<SaaSAccount>('/auth/me', { headers: bearer(tokens) })
    }
    const result = accountSession(account)
    if (
      tokens !== saved.tokens ||
      saved.account?.id !== account.id ||
      saved.account.personal_workspace_id !== account.personal_workspace_id ||
      saved.account.email !== account.email
    ) {
      saveTokens(tokens, account)
    }
    return result
  } catch (error) {
    if (error instanceof ResponseError && error.status === 401) {
      workspaceAccess = false
      return { account: null, needsAuthorization: true }
    }
    if (
      error instanceof Error &&
      error.message === 'saas_account_unavailable' &&
      saved.account &&
      workspace?.inspect(saasWorkspaceKey(origin(), saved.account)) === 'ready'
    ) {
      return accountSession(saved.account, true)
    }
    throw error
  }
}

function session(): Promise<SaaSSession> {
  if (signingOut) {
    return signingOut.then(() => session())
  }
  if (pending) {
    throw new Error('Authorization is in progress')
  }
  refresh ??= currentSession().finally(() => {
    refresh = undefined
  })
  return refresh
}

function billingSession(
  initial: SaaSSession,
  saved: ReturnType<typeof readTokens>,
  bootKey: string | null | undefined,
  isPending: boolean,
  isSigningOut: boolean,
  isRestarting: boolean
) {
  const account = initial.account
  if (
    !bootKey ||
    !account ||
    initial.offline ||
    initial.workspace !== 'ready' ||
    !saved ||
    saved.account?.id !== account.id ||
    isPending ||
    isSigningOut ||
    isRestarting
  ) {
    return null
  }
  return { account, tokens: saved.tokens }
}

function billingSnapshotMatches(
  snapshot: SaaSSpaceSnapshot,
  account: SaaSAccount,
  generation: number,
  currentGeneration: number
) {
  return (
    snapshot.context.user_id === account.id &&
    snapshot.context.personal_workspace_id === account.personal_workspace_id &&
    !snapshot.issue &&
    generation === currentGeneration
  )
}

function billingSessionMatches(
  current: SaaSSession,
  accountId: string,
  generation: number,
  currentGeneration: number,
  isPending: boolean,
  isSigningOut: boolean,
  isRestarting: boolean
) {
  return (
    generation === currentGeneration &&
    current.account?.id === accountId &&
    current.workspace === 'ready' &&
    !isPending &&
    !isSigningOut &&
    !isRestarting
  )
}

let pending: AbortController | undefined
async function signIn(): Promise<SaaSAccount> {
  if (pending || signingOut) {
    throw new Error('An account operation is already in progress')
  }
  assertStorage()
  const base = origin()
  const { verifier, challenge } = generatePkcePair()
  const state = generateState()
  const controller = new AbortController()
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(600_000)])
  pending = controller
  let redirectUri = ''
  const server = createServer()
  try {
    if (refresh) {
      await refresh.catch(() => undefined)
    }
    // Report an unreachable account service before waiting for the browser callback.
    await request('/health/live', { signal })
    signal.throwIfAborted()
    const code = await new Promise<string>((resolve, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), { once: true })
      server.once('error', reject)
      server.on('request', (incoming, response) => {
        let callback: URL
        try {
          callback = new URL(incoming.url ?? '/', redirectUri)
        } catch {
          response.writeHead(400).end('Invalid Hermes callback')
          return
        }
        if (
          incoming.method !== 'GET' ||
          callback.pathname !== '/auth/callback' ||
          callback.origin !== new URL(redirectUri).origin ||
          callback.searchParams.get('state') !== state
        ) {
          response.writeHead(400).end('Invalid Hermes callback')
          return
        }
        response.setHeader('Cache-Control', 'no-store')
        try {
          const result = parseLoopbackCallback(callback.toString(), state)
          response.end('Hermes received the authorization. Return to the desktop app.')
          resolve(result.code)
        } catch (error) {
          response.end('Hermes authorization was cancelled or could not be completed.')
          reject(error)
        }
      })
      server.listen(0, '127.0.0.1', () => {
        const address = server.address()
        if (typeof address !== 'object' || !address) {
          reject(new Error('Cannot open Hermes callback'))
          return
        }
        redirectUri = 'http://127.0.0.1:' + address.port + '/auth/callback'
        const url = new URL('/oauth/authorize', base)
        url.search = new URLSearchParams({
          client_id: 'hermes-desktop',
          redirect_uri: redirectUri,
          state,
          code_challenge: challenge,
          code_challenge_method: 'S256'
        }).toString()
        void shell.openExternal(url.toString()).catch(reject)
      })
    })
    signal.throwIfAborted()
    const tokens = await tokenRequest('/auth/desktop/token', {
      client_id: 'hermes-desktop',
      redirect_uri: redirectUri,
      code,
      code_verifier: verifier
    })
    signal.throwIfAborted()
    const identity = await request<SaaSAccount>('/auth/me', { headers: bearer(tokens) })
    signal.throwIfAborted()
    saasWorkspaceKey(base, identity)
    saveTokens(tokens, identity)
    workspaceAccess = false
    return identity
  } catch (error) {
    if (controller.signal.aborted || error instanceof NativeLoginCancelledError) {
      throw new Error('saas_account_cancelled')
    }
    throw error
  } finally {
    pending = undefined
    server.close()
  }
}

async function finishSignOut(localOnly: boolean) {
  if (pending) {
    throw new Error('Cancel the current authorization first')
  }
  if (refresh) {
    await refresh.catch(() => undefined)
  }
  const tokens = localOnly ? null : readTokens()?.tokens
  if (tokens) {
    try {
      await request('/auth/logout', { method: 'POST', headers: bearer(tokens) })
    } catch (error) {
      if (!(error instanceof ResponseError) || error.status !== 401) {
        throw error
      }
    }
  }
  workspaceAccess = false
  rmSync(storagePath(), { force: true })
  workspace?.deactivate()
  return { revoked: !localOnly }
}

function signOut(localOnly: boolean) {
  signingOut ??= finishSignOut(localOnly).finally(() => {
    signingOut = undefined
  })
  return signingOut
}

export function registerSaaSAccount(
  ownsWindow: (sender: Electron.WebContents) => boolean,
  root: string,
  workspaceStorage: ReturnType<typeof createSaaSWorkspaceStorage> | null,
  restart: () => void
) {
  storageRoot = root
  workspace = workspaceStorage
  let restarting = false

  if (workspaceStorage?.bootKey && process.env.HERMES_SAAS_MODELS === '1') {
    startModelBridge(
      workspaceStorage.scope,
      origin(),
      async () => {
        const snapshot = await session()
        const active = readTokens()
        if (
          !active ||
          !snapshot.account ||
          snapshot.offline ||
          snapshot.workspace !== 'ready' ||
          signingOut ||
          restarting ||
          snapshot.account.id !== active.account?.id
        ) {
          throw new Error('Workspace unavailable')
        }
        return bearer(active.tokens).Authorization
      },
      () => {
        const selection = createSaaSSpaceStorage(workspaceStorage.scope).read()
        return selection.kind === 'enterprise' ? selection.tenant_id : undefined
      },
      async path => {
        const api = await releaseAccess()
        const route = installedConnectorPath(api.scope, path)
        if (!route) {
          throw new Error('release_scope_changed')
        }
        api.guard()
        return { route, authorization: api.authorization }
      }
    )
  }

  function restartWorkspace() {
    restarting = true
    workspaceAccess = false
    restart()
  }

  async function context(): Promise<SaaSAccountContext> {
    const snapshot = await session()
    const saved = readTokens()
    if (!snapshot.account || snapshot.offline || snapshot.workspace !== 'ready' || !saved || signingOut || restarting) {
      throw new Error('Sign in and open your workspace to view enterprise access')
    }
    const result = await request<SaaSAccountContext>('/api/v1/context', { headers: bearer(saved.tokens) })
    if (
      pending ||
      signingOut ||
      restarting ||
      result.user_id !== snapshot.account.id ||
      result.personal_workspace_id !== snapshot.account.personal_workspace_id
    ) {
      throw new Error('The account changed while loading enterprise access')
    }
    return result
  }

  const spaces = workspaceStorage
    ? createSaaSSpaceController(createSaaSSpaceStorage(workspaceStorage.scope), context, async tenantId => {
        const saved = readTokens()
        if (!saved || pending || signingOut || restarting) {
          throw new Error('The account changed before leaving the enterprise')
        }
        await request(`/api/v1/tenants/${encodeURIComponent(tenantId)}/memberships/me/leave`, {
          method: 'POST',
          headers: bearer(saved.tokens)
        })
      })
    : null

  function spaceController() {
    if (!spaces) {
      throw new Error('Workspace selection is unavailable')
    }
    return spaces
  }

  function enterpriseProfilePrefix(userId: string, space: Extract<SaaSSpaceSelection, { kind: 'enterprise' }>) {
    return (
      'saas-tenant-' +
      createHash('sha256')
        .update(JSON.stringify([userId, space.tenant_id, space.membership_id]))
        .digest('hex')
        .slice(0, 20) +
      '-'
    )
  }

  function profileScope(snapshot: SaaSSpaceSnapshot): SaaSSpaceSnapshot {
    return snapshot.selection.kind === 'enterprise'
      ? { ...snapshot, profile_prefix: enterpriseProfilePrefix(snapshot.context.user_id, snapshot.selection) }
      : snapshot
  }

  let spaceGeneration = 0
  async function releaseAccess() {
    const generation = spaceGeneration
    const snapshot = await spaceController().read()
    const { selection, context } = snapshot
    const saved = readTokens()
    if (
      !workspaceStorage?.bootKey ||
      selection.kind !== 'enterprise' ||
      snapshot.issue ||
      !saved ||
      saved.account?.id !== context.user_id ||
      !context.memberships.some(
        member =>
          member.membership_id === selection.membership_id &&
          member.tenant_id === selection.tenant_id &&
          member.status === 'active' &&
          member.permissions.includes('catalog.read')
      )
    ) {
      throw new Error('release_scope_changed')
    }
    function guard() {
      if (
        generation !== spaceGeneration ||
        pending ||
        signingOut ||
        restarting ||
        !workspaceAccess ||
        readTokens()?.account?.id !== context.user_id
      ) {
        throw new Error('release_scope_changed')
      }
    }
    guard()
    const headers = bearer(saved.tokens)
    return {
      scope: {
        ...selection,
        user_id: context.user_id,
        prefix: enterpriseProfilePrefix(context.user_id, selection),
        hermesHome: workspaceStorage.hermesHome
      },
      guard,
      authorization: headers.Authorization,
      get: <T>(route: string) => request<T>(route, { headers }),
      download: (route: string) => requestResponse(route, { headers }, 30_000)
    }
  }
  const releases = createReleaseCatalog(releaseAccess, app.getVersion())

  async function billing(input?: unknown): Promise<SaaSBillingOverview> {
    const initial = await session()
    const access = billingSession(
      initial,
      readTokens(),
      workspaceStorage?.bootKey,
      Boolean(pending),
      Boolean(signingOut),
      restarting
    )
    if (!access) {
      throw new Error('saas_account_unavailable')
    }
    const generation = spaceGeneration
    const snapshot = await spaceController().read()
    if (!billingSnapshotMatches(snapshot, access.account, generation, spaceGeneration)) {
      throw new Error('saas_account_unavailable')
    }
    const tenant = snapshot.selection.kind === 'enterprise' ? snapshot.selection.tenant_id : undefined
    const suffix = tenant ? '?tenant_id=' + encodeURIComponent(tenant) : ''
    const headers = bearer(access.tokens)
    const orderId = input === undefined ? undefined : await purchaseOrder(request, headers, snapshot, input)
    // An issued order must never be paired with a balance read before its grant committed.
    const purchases = await readPurchases(request, headers, snapshot, orderId)
    const [balance, entries, calls] = await Promise.all([
      request<SaaSBillingOverview['balance']>('/api/v1/credits/balance' + suffix, { headers }),
      request<SaaSBillingOverview['entries']>('/api/v1/credits/entries' + suffix + (suffix ? '&' : '?') + 'limit=10', {
        headers
      }),
      request<SaaSBillingOverview['calls']>('/api/v1/credits/calls' + suffix + (suffix ? '&' : '?') + 'limit=50', {
        headers
      })
    ])
    const current = await session()
    if (
      !billingSessionMatches(
        current,
        access.account.id,
        generation,
        spaceGeneration,
        Boolean(pending),
        Boolean(signingOut),
        restarting
      )
    ) {
      throw new Error('saas_account_unavailable')
    }
    if (
      purchases &&
      (purchases.account_id !== balance.account_id ||
        purchases.buyer_id !== access.account.id ||
        purchases.tenant_id !== (tenant ?? null) ||
        (orderId && purchases.orders[0]?.id !== orderId) ||
        purchases.orders.some(
          order =>
            order.account_id !== balance.account_id ||
            order.buyer_id !== access.account.id ||
            order.tenant_id !== (tenant ?? null)
        ))
    ) {
      throw new Error('saas_account_unavailable')
    }
    return { userId: access.account.id, tenantId: tenant ?? null, balance, entries, calls, purchases }
  }

  const taskIdPattern = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i

  async function startTask(value?: unknown): Promise<SaaSStartedTask> {
    if (
      !value ||
      typeof value !== 'object' ||
      !('request_id' in value) ||
      !('user_id' in value) ||
      !('space' in value) ||
      !('profile' in value) ||
      typeof value.request_id !== 'string' ||
      !taskIdPattern.test(value.request_id) ||
      typeof value.profile !== 'string' ||
      value.profile.length > 128
    ) {
      throw new Error('Invalid workspace task')
    }

    const space = selectionFrom(value.space)
    const current = await session()
    const saved = readTokens()
    if (
      signingOut ||
      restarting ||
      !saved ||
      !current.account ||
      current.offline ||
      current.workspace !== 'ready' ||
      current.account.id !== value.user_id
    ) {
      throw new Error('saas_account_unavailable')
    }

    const owner = await request<SaaSTaskOwner>('/api/v1/tasks', {
      method: 'POST',
      headers: { ...bearer(saved.tokens), 'Content-Type': 'application/json' },
      body: JSON.stringify({ request_id: value.request_id, space })
    })
    if (
      signingOut ||
      restarting ||
      owner.user_id !== current.account.id ||
      JSON.stringify(selectionFrom(owner.space)) !== JSON.stringify(space) ||
      owner.payer_id !== (space.kind === 'personal' ? current.account.personal_workspace_id : space.tenant_id)
    ) {
      throw new Error('The workspace changed while preparing the task')
    }
    if (space.kind === 'personal') {
      return { owner, profile: value.profile }
    }
    const prefix = enterpriseProfilePrefix(owner.user_id, space)
    const sameProfileScope =
      value.profile.startsWith(prefix) && /^[a-f0-9]{20}$/.test(value.profile.slice(prefix.length))
    const logicalProfile = value.profile.startsWith('saas-tenant-') ? 'default' : value.profile
    const profile = sameProfileScope
      ? value.profile
      : prefix + createHash('sha256').update(logicalProfile).digest('hex').slice(0, 20)
    return { owner, profile }
  }

  function bindTask(value?: unknown) {
    assertSaaSWorkspaceAccess()
    const record = value as Partial<SaaSSessionTask> | undefined
    if (
      !workspaceStorage ||
      !workspaceStorage.bootKey ||
      signingOut ||
      restarting ||
      !record ||
      typeof record.taskId !== 'string' ||
      !taskIdPattern.test(record.taskId) ||
      typeof record.sessionId !== 'string' ||
      !record.sessionId ||
      record.sessionId.length > 256 ||
      typeof record.profile !== 'string' ||
      record.profile.length > 128 ||
      (record.connectionId !== null && (typeof record.connectionId !== 'string' || record.connectionId.length > 256))
    ) {
      throw new Error('Invalid session task binding')
    }
    const key = taskKey(record.connectionId, record.profile, record.sessionId)
    const file = path.join(workspaceStorage.scope, 'saas-tasks', key + '.json')
    let previous: SaaSSessionTask | undefined
    try {
      previous = JSON.parse(readFileSync(file, 'utf8'))
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
        throw error
      }
    }
    if (previous) {
      if (previous.taskId !== record.taskId) {
        throw new Error('This session already has a different task owner')
      }
      return
    }
    mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 })
    writeSecretFileAtomic(
      file,
      JSON.stringify({
        connectionId: record.connectionId,
        profile: record.profile,
        sessionId: record.sessionId,
        taskId: record.taskId
      })
    )
  }

  async function openWorkspace(decision?: unknown) {
    if (!workspace || pending || signingOut) {
      throw new Error('The workspace cannot be changed now')
    }
    if (decision === 'guest') {
      if (readTokens()) {
        throw new Error('Sign out before opening a guest workspace')
      }
      if (workspace.bootKey !== null) {
        workspace.deactivate()
        restartWorkspace()
      } else {
        workspaceAccess = true
      }
      return
    }
    const snapshot = await session()
    const account = snapshot.account
    if (snapshot.offline || !account || pending || signingOut || restarting) {
      throw new Error('Sign in to open this workspace')
    }
    const key = saasWorkspaceKey(origin(), account)
    if (decision === 'adopt' || decision === 'separate') {
      workspace.decide(key, decision === 'adopt')
      if (decision === 'separate') {
        workspaceAccess = true
        return
      }
    } else if (decision !== undefined || snapshot.workspace !== 'restart-required') {
      throw new Error('The workspace is already open')
    }
    workspace.activate(key)
    restartWorkspace()
  }

  ipcMain.on('hermes:saas-account:enabled', event => {
    event.returnValue = saasAccountEnabled()
  })
  const actions = {
    account: async () => (await session()).account,
    session,
    context,
    space: () => spaceController().read().then(profileScope),
    selectSpace: (selection: unknown) => {
      spaceGeneration++
      return spaceController().select(selection).then(profileScope)
    },
    leaveEnterprise: () => {
      spaceGeneration++
      return spaceController().leaveEnterprise().then(profileScope)
    },
    catalog: releases.catalog,
    billing: () => billing(),
    purchase: (input: unknown) => billing(input),
    installRelease: releases.install,
    updateRelease: releases.update,
    rollbackRelease: releases.rollback,
    connectorAction: async (value: unknown) => {
      const input = value as SaaSConnectorAction
      const api = await releaseAccess()
      await runConnectorAction(
        api.scope,
        input,
        api.authorization,
        async route => {
          await shell.openExternal(new URL(route, origin()).toString())
        },
        async (route, headers) => request(route, { method: 'POST', headers })
      )
      api.guard()
    },
    startTask,
    bindTask,
    openJoin: async () => {
      assertSaaSWorkspaceAccess()
      await shell.openExternal(new URL('/join', origin()).toString())
    },
    openEnterprise: async () => {
      const scope = await context()
      const membership = scope.memberships.find(item => item.permissions.includes('tenant.departments.manage'))
      if (!membership) {
        throw new Error('Enterprise administration is unavailable for this account')
      }
      await shell.openExternal(new URL('/enterprise/' + encodeURIComponent(membership.tenant_id), origin()).toString())
    },
    openWorkspace,
    signIn,
    cancel: () => pending?.abort(),
    signOut: async (localOnly: unknown) => {
      spaceGeneration++
      const result = await signOut(localOnly === true)
      if (workspace?.bootKey && !restarting) {
        restartWorkspace()
      }
      return result
    }
  }
  for (const [action, handler] of Object.entries(actions)) {
    ipcMain.handle('hermes:saas-account:' + action, (event, argument?: unknown) => {
      if (!event.senderFrame || event.senderFrame !== event.sender.mainFrame || !ownsWindow(event.sender)) {
        throw new Error('Invalid Hermes account request')
      }
      if (restarting) {
        throw new Error('Workspace restart is in progress')
      }
      return handler(argument)
    })
  }
}
