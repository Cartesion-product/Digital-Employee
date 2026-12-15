// @vitest-environment node
import { once } from 'node:events'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import path from 'node:path'

import { expect, it, vi } from 'vitest'

import { startModelBridge, taskKey } from './saas-model'

it('scopes the menu to the selected enterprise and existing chats to their bound task', async () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'zeroth-model-test-'))
  const upstream = createServer((request, response) => {
    response.setHeader('content-type', 'application/json')
    response.end(JSON.stringify({ route: request.url }))
  })
  upstream.listen(0, '127.0.0.1')
  await once(upstream, 'listening')
  const address = upstream.address()
  if (!address || typeof address === 'string') {throw new Error('No test address')}
  let tenant: string | undefined = 'alpha'
  vi.stubEnv('HERMES_SAAS_MODEL_BRIDGE', '')
  const bridge = startModelBridge(directory, 'http://127.0.0.1:' + address.port, async () => 'Bearer test', () => tenant)
  try {
    await once(bridge, 'listening')
    const info = JSON.parse(readFileSync(path.join(directory, 'saas-model.json'), 'utf8'))
    const get = async (suffix: string) => {
      const result = await fetch('http://127.0.0.1:' + info.port + suffix, {
        headers: { Authorization: 'Bearer ' + info.ticket }
      })
      expect(result.status).toBe(200)
      return (await result.json() as { route: string }).route
    }
    expect(await get('/models')).toBe('/api/v1/models?tenant_id=alpha')
    tenant = undefined
    expect(await get('/models')).toBe('/api/v1/models')
    const key = taskKey(null, 'profile', 'chat')
    const taskId = '00000000-0000-4000-8000-000000000001'
    mkdirSync(path.join(directory, 'saas-tasks'))
    writeFileSync(path.join(directory, 'saas-tasks', key + '.json'), JSON.stringify({
      taskId, profile: 'profile', sessionId: 'chat', connectionId: null
    }))
    expect(await get('/' + key + '/models')).toBe('/api/v1/models?task_id=' + taskId)
  } finally {
    bridge.close()
    upstream.close()
    vi.unstubAllEnvs()
    rmSync(directory, { recursive: true, force: true })
  }
})
