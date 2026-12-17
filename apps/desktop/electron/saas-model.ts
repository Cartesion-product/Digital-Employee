import { createHash, randomBytes } from 'node:crypto'
import { mkdirSync, readFileSync } from 'node:fs'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import path from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'

import { writeSecretFileAtomic } from './hardening'
import type { SaaSSessionTask } from './saas-account-types'

export function taskKey(connection: string | null, profile: string, session: string) {
  return createHash('sha256')
    .update(JSON.stringify([connection, profile, session]))
    .digest('hex')
}

const modelErrors = new Map([
  ['insufficient_personal_credits', '个人可用积分不足，请在账号设置中查看余额和在途预占。'],
  ['insufficient_enterprise_credits', '企业共享池可用积分不足，请联系企业管理员。'],
  ['model_denied', '此模型已下架或超出可用范围，请重新选择。'],
  ['task_department_unavailable', '原计费部门已不可用，请在账号设置中选择新部门并新建对话。'],
  ['task_membership_unavailable', '原企业成员权限已失效，请在账号设置中刷新工作空间。']
])

// Only local copy may cross the model bridge. Never relay an upstream error body.
async function modelErrorMessage(result: Response) {
  const body = (await result.json().catch(() => null)) as { error?: { code?: string } } | null
  const code = body?.error?.code
  if (code === 'quota_exceeded') {
    const scope = result.headers.get('X-Quota-Scope')
    const label = scope === 'employee' ? '员工' : scope === 'department' ? '部门' : '企业'
    return label + '本月可用额度不足，请联系企业管理员调整限额。'
  }
  return code ? modelErrors.get(code) : undefined
}

function fail(response: ServerResponse, status: number, message = 'Zeroth AI request unavailable') {
  if (response.headersSent) {
    response.destroy()
    return
  }
  response.writeHead(status, { 'Content-Type': 'application/json' })
  response.end(JSON.stringify({ error: { message } }))
}

// The gateway gets a loopback-only capability. Neither account nor provider
// credentials are handed to a profile, the renderer, or an agent tool.
async function readBody(request: IncomingMessage, limit: number) {
  const parts: Buffer[] = []
  let bytes = 0
  for await (const part of request) {
    bytes += part.length
    if (bytes > limit) {
      return
    }
    parts.push(part)
  }
  return Buffer.concat(parts)
}

type ConnectorTarget = { route: string; authorization: string }
type ResolvedTarget = { route: string; body?: Buffer; authorization?: string; mcpPath: boolean }
type BridgeFailure = { status: number }
type BridgeOptions = {
  scope: string
  origin: string
  authorize: () => Promise<string>
  tenant: () => string | undefined
  connector?: (path: string) => Promise<ConnectorTarget>
  ticket: string
  mcpTicket: string
}

async function connectorTarget(
  request: IncomingMessage,
  mcpPath: string,
  connector: BridgeOptions['connector']
): Promise<ResolvedTarget | BridgeFailure> {
  if (!connector || request.method !== 'POST') {
    return { status: 405 }
  }
  const body = await readBody(request, 2 * 1024 * 1024)
  if (!body) {
    return { status: 413 }
  }
  const target = await connector(mcpPath).catch(() => null)
  if (!target) {
    return { status: 403 }
  }
  return { ...target, body, mcpPath: true }
}

async function taskTarget(
  request: IncomingMessage,
  scope: string,
  tenant: BridgeOptions['tenant']
): Promise<ResolvedTarget | BridgeFailure> {
  if (request.method === 'GET' && request.url === '/models') {
    const id = tenant()
    return { route: id ? '/api/v1/models?tenant_id=' + encodeURIComponent(id) : '/api/v1/models', mcpPath: false }
  }
  const match = /^\/([a-f0-9]{64})\/(models|chat\/completions)$/.exec(request.url ?? '')
  if (!match || request.method !== (match[2] === 'models' ? 'GET' : 'POST')) {
    return { status: 404 }
  }
  const record = JSON.parse(readFileSync(path.join(scope, 'saas-tasks', match[1] + '.json'), 'utf8')) as SaaSSessionTask
  if (
    !/^[a-f0-9-]{36}$/i.test(record.taskId) ||
    taskKey(record.connectionId, record.profile, record.sessionId) !== match[1]
  ) {
    return { status: 403 }
  }
  if (match[2] === 'models') {
    return { route: '/api/v1/models?task_id=' + record.taskId, mcpPath: false }
  }
  const body = await readBody(request, 16 * 1024 * 1024)
  if (!body) {
    return { status: 413 }
  }
  return { route: '/api/v1/tasks/' + record.taskId + '/chat/completions', body, mcpPath: false }
}

async function resolveTarget(
  request: IncomingMessage,
  options: BridgeOptions
): Promise<ResolvedTarget | BridgeFailure> {
  const mcpPath = request.url?.startsWith('/mcp/') ? request.url : undefined
  return mcpPath
    ? connectorTarget(request, mcpPath, options.connector)
    : taskTarget(request, options.scope, options.tenant)
}

function hasBridgeTicket(request: IncomingMessage, mcpPath: string | undefined, options: BridgeOptions) {
  const ticket = mcpPath ? options.mcpTicket : options.ticket
  return !request.headers.origin && request.headers.authorization === 'Bearer ' + ticket
}

async function forwardTarget(
  request: IncomingMessage,
  response: ServerResponse,
  target: ResolvedTarget,
  options: BridgeOptions,
  abort: AbortController
) {
  const authorization = target.authorization ?? (await options.authorize())
  const result = await fetch(options.origin + target.route, {
    method: request.method,
    body: target.body ? new Uint8Array(target.body) : undefined,
    headers: { Authorization: authorization, 'Content-Type': 'application/json' },
    signal: AbortSignal.any([abort.signal, AbortSignal.timeout(180_000)]),
    redirect: 'error'
  })
  if (target.mcpPath && result.status === 202) {
    await result.body?.cancel()
    response.writeHead(202)
    response.end()
    return
  }
  if (!result.ok || !result.body) {
    if (!target.mcpPath && result.status >= 400 && result.status < 500) {
      fail(response, result.status, await modelErrorMessage(result))
    } else {
      await result.body?.cancel()
      fail(response, result.status)
    }
    return
  }
  response.writeHead(200, { 'Content-Type': result.headers.get('content-type') ?? 'application/json' })
  await pipeline(Readable.from(result.body), response)
}

async function serveBridgeRequest(request: IncomingMessage, response: ServerResponse, options: BridgeOptions) {
  const abort = new AbortController()
  response.on('close', () => abort.abort())
  try {
    const mcpPath = request.url?.startsWith('/mcp/') ? request.url : undefined
    if (!hasBridgeTicket(request, mcpPath, options)) {
      return fail(response, 403)
    }
    const target = await resolveTarget(request, options)
    if ('status' in target) {
      return fail(response, target.status)
    }
    await forwardTarget(request, response, target, options, abort)
  } catch {
    fail(response, 503)
  }
}

export function startModelBridge(
  scope: string,
  origin: string,
  authorize: () => Promise<string>,
  tenant: () => string | undefined,
  connector?: (path: string) => Promise<{ route: string; authorization: string }>
) {
  const mcpTicket = randomBytes(32).toString('hex')
  const ticket = randomBytes(32).toString('hex')
  const file = path.join(scope, 'saas-model.json')
  const options: BridgeOptions = { scope, origin, authorize, tenant, connector, ticket, mcpTicket }
  const server = createServer((request, response) => serveBridgeRequest(request, response, options))
  mkdirSync(scope, { recursive: true, mode: 0o700 })
  process.env.HERMES_SAAS_MODEL_BRIDGE = file
  server.listen(0, '127.0.0.1', () => {
    const address = server.address()
    if (address && typeof address !== 'string') {
      writeSecretFileAtomic(
        file,
        JSON.stringify({ port: address.port, ticket, mcpTicket: connector ? mcpTicket : undefined })
      )
    }
  })
  server.unref()
  return server
}
