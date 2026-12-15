import { readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'

import { app, ipcMain, safeStorage, shell } from 'electron'

import { generatePkcePair, generateState, NativeLoginCancelledError, parseLoopbackCallback } from './native-oauth'
import type { SaaSAccount } from './saas-account-types'

interface Tokens {
  access_token: string
  refresh_token: string
}

class ResponseError extends Error {
  constructor(readonly status: number) {
    super('Hermes account service returned an error')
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

async function request<T>(route: string, init?: RequestInit): Promise<T> {
  const url = origin() + route
  let response: Response
  try {
    response = await fetch(url, {
      ...init,
      redirect: 'error',
      signal: init?.signal ? AbortSignal.any([init.signal, AbortSignal.timeout(10_000)]) : AbortSignal.timeout(10_000)
    })
  } catch {
    throw new Error('saas_account_unavailable')
  }
  if (response.status >= 500) {
    throw new Error('saas_account_unavailable')
  }
  if (!response.ok) {
    throw new ResponseError(response.status)
  }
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
  return path.join(app.getPath('userData'), 'saas-account.enc')
}

function assertStorage() {
  if (!safeStorage.isEncryptionAvailable() || safeStorage.getSelectedStorageBackend?.() === 'basic_text') {
    throw new Error('Secure account storage is unavailable')
  }
}

function readTokens(): Tokens | null {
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
  return saved.origin === origin() ? saved.tokens : null
}

function saveTokens(tokens: Tokens) {
  assertStorage()
  const file = storagePath()
  const encrypted = safeStorage.encryptString(JSON.stringify({ origin: origin(), tokens }))
  writeFileSync(file + '.tmp', encrypted, { mode: 0o600 })
  renameSync(file + '.tmp', file)
}

function bearer(tokens: Tokens) {
  return { Authorization: 'Bearer ' + tokens.access_token }
}

let refresh: Promise<SaaSAccount | null> | undefined
async function currentAccount(): Promise<SaaSAccount | null> {
  const tokens = readTokens()
  if (!tokens) {
    return null
  }
  try {
    return await request<SaaSAccount>('/auth/me', { headers: bearer(tokens) })
  } catch (error) {
    if (!(error instanceof ResponseError) || error.status !== 401) {
      throw error
    }
  }
  try {
    const replacement = await tokenRequest('/auth/refresh', { refresh_token: tokens.refresh_token })
    saveTokens(replacement)
    return await request<SaaSAccount>('/auth/me', { headers: bearer(replacement) })
  } catch (error) {
    if (!(error instanceof ResponseError) || error.status !== 401) {
      throw error
    }
    rmSync(storagePath(), { force: true })
    return null
  }
}

function account() {
  refresh ??= currentAccount().finally(() => {
    refresh = undefined
  })
  return refresh
}

let pending: AbortController | undefined
async function signIn(): Promise<SaaSAccount> {
  if (pending) {
    throw new Error('A sign-in is already in progress')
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
    saveTokens(tokens)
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

async function signOut() {
  if (refresh) {
    await refresh
  }
  const tokens = readTokens()
  if (tokens) {
    try {
      await request('/auth/logout', { method: 'POST', headers: bearer(tokens) })
    } catch (error) {
      if (!(error instanceof ResponseError) || error.status !== 401) {
        throw error
      }
    }
  }
  rmSync(storagePath(), { force: true })
}

export function registerSaaSAccount(ownsWindow: (sender: Electron.WebContents) => boolean) {
  const actions = { account, signIn, cancel: () => pending?.abort(), signOut }
  for (const [action, handler] of Object.entries(actions)) {
    ipcMain.handle('hermes:saas-account:' + action, event => {
      if (!event.senderFrame || event.senderFrame !== event.sender.mainFrame || !ownsWindow(event.sender)) {
        throw new Error('Invalid Hermes account request')
      }
      return handler()
    })
  }
}
