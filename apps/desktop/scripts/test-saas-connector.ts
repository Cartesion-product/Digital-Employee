// Isolated cross-process fixture invoked by saas/api/tests/test_connector_agent.py.
import { once } from 'node:events'
import { createInterface } from 'node:readline'

import { installedConnectorPath } from '../electron/saas-connector'
import { startModelBridge } from '../electron/saas-model'
import { installRelease, verifyReleaseManifest } from '../electron/saas-release'

async function main() {
  const lines = createInterface({ input: process.stdin })
  const [line] = await once(lines, 'line')
  const { scope, origin, authorization, release } = JSON.parse(line)
  const base = origin + '/api/v1/tenants/' + scope.tenant_id
  const get = (path: string) => fetch(base + path, { headers: { authorization }, redirect: 'error' })
  const manifest = await (await get('/releases/' + release + '/manifest')).json()
  const keys = await (await get('/release-keys')).json()
  verifyReleaseManifest(manifest, keys, scope.tenant_id, release)
  const installed = await installRelease(
    scope, manifest, null, () => get('/releases/' + release + '/download'), async () => {}
  )
  const bridge = startModelBridge(scope.hermesHome, origin, async () => authorization, () => scope.tenant_id, async path => {
    const route = installedConnectorPath(scope, path)
    if (!route) {throw new Error('Invalid installation')}
    return { route, authorization }
  })
  await once(bridge, 'listening')
  process.stdout.write(installed.profile + '\n')
  await once(lines, 'close')
  bridge.close()
}

void main()
