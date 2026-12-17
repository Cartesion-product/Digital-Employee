import { createHash, randomBytes } from 'node:crypto'
import { mkdirSync, readFileSync } from 'node:fs'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import path from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'

import { writeSecretFileAtomic } from './hardening'
import type { SaaSSessionTask } from './saas-account-types'

export function taskKey(connection: string | null, profile: string, session: string) {
  return createHash('sha256').update(JSON.stringify([connection, profile, session])).digest('hex')
}

function fail(response: ServerResponse, status: number) {
  if (response.headersSent) {
    response.destroy()
    return
  }
  response.writeHead(status, { 'Content-Type': 'application/json' })
  response.end(JSON.stringify({ error: { message: 'Zeroth AI request unavailable' } }))
}

// The gateway gets a loopback-only capability. Neither account nor provider
// credentials are handed to a profile, the renderer, or an agent tool.
async function readBody(request: IncomingMessage, limit: number) {
  const parts: Buffer[] = []
  let bytes = 0
  for await (const part of request) {
    bytes += part.length
    if (bytes > limit) {return}
    parts.push(part)
  }
  return Buffer.concat(parts)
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
  const server = createServer(async (request, response) => {
    const abort = new AbortController()
    response.on('close', () => abort.abort())
    try {
      const mcpPath = request.url?.startsWith('/mcp/') ? request.url : undefined
      if (request.headers.origin || request.headers.authorization !== 'Bearer ' + (mcpPath ? mcpTicket : ticket)) {
        return fail(response, 403)
      }
      let route: string
      let body: Buffer | undefined
      let authorization: string | undefined
      if (mcpPath) {
        if (!connector || request.method !== 'POST') {return fail(response, 405)}
        body = await readBody(request, 2 * 1024 * 1024)
        if (!body) {return fail(response, 413)}
        const target = await connector(mcpPath).catch(() => null)
        if (!target) {return fail(response, 403)}
        route = target.route
        authorization = target.authorization
      } else if (request.method === 'GET' && request.url === '/models') {
        const id = tenant()
        route = id ? '/api/v1/models?tenant_id=' + encodeURIComponent(id) : '/api/v1/models'
      } else {
        const match = /^\/([a-f0-9]{64})\/(models|chat\/completions)$/.exec(request.url ?? '')
        if (!match || request.method !== (match[2] === 'models' ? 'GET' : 'POST')) {return fail(response, 404)}
        const record = JSON.parse(readFileSync(path.join(scope, 'saas-tasks', match[1] + '.json'), 'utf8')) as SaaSSessionTask
        if (!/^[a-f0-9-]{36}$/i.test(record.taskId) ||
            taskKey(record.connectionId, record.profile, record.sessionId) !== match[1]) {
          return fail(response, 403)
        }
        if (match[2] === 'models') {
          route = '/api/v1/models?task_id=' + record.taskId
        } else {
          route = '/api/v1/tasks/' + record.taskId + '/chat/completions'
          body = await readBody(request, 16 * 1024 * 1024)
          if (!body) {return fail(response, 413)}
        }
      }
      authorization ??= await authorize()
      const result = await fetch(origin + route, {
        method: request.method,
        body: body ? new Uint8Array(body) : undefined,
        headers: { Authorization: authorization, 'Content-Type': 'application/json' },
        signal: AbortSignal.any([abort.signal, AbortSignal.timeout(180_000)]),
        redirect: 'error'
      })
      if (mcpPath && result.status === 202) {
        await result.body?.cancel()
        response.writeHead(202)
        return response.end()
      }
      if (!result.ok || !result.body) {
        await result.body?.cancel()
        return fail(response, result.status)
      }
      response.writeHead(200, { 'Content-Type': result.headers.get('content-type') ?? 'application/json' })
      await pipeline(Readable.from(result.body), response)
    } catch {
      fail(response, 503)
    }
  })
  mkdirSync(scope, { recursive: true, mode: 0o700 })
  process.env.HERMES_SAAS_MODEL_BRIDGE = file
  server.listen(0, '127.0.0.1', () => {
    const address = server.address()
    if (address && typeof address !== 'string') {
      writeSecretFileAtomic(file, JSON.stringify({ port: address.port, ticket, mcpTicket: connector ? mcpTicket : undefined }))
    }
  })
  server.unref()
  return server
}
