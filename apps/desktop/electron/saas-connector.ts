import type { SaaSConnectorAction } from './saas-account-types'
import { installedForProfile, type ReleaseScope } from './saas-release'

const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/
const local = /^\/mcp\/(saas-tenant-[a-f0-9]{20}-[a-f0-9]{20})\/([a-f0-9-]{36})\/([a-f0-9-]{36})$/

export function connectorPath(
  scope: ReleaseScope,
  release: string,
  connector: string,
  action: 'status' | 'authorize' | 'revoke' | 'mcp'
) {
  if (![scope.tenant_id, scope.membership_id, scope.department_id, release, connector].every(value => uuid.test(value))) {
    throw new Error('Invalid connector')
  }
  const query = new URLSearchParams({
    membership_id: scope.membership_id,
    department_id: scope.department_id,
    release_id: release
  })
  const root = action === 'authorize' ? '/enterprise/' : '/api/v1/tenants/'
  return root + scope.tenant_id + '/connectors/' + connector + '/' + action + '?' + query.toString()
}

export function actionPath(scope: ReleaseScope, input: SaaSConnectorAction) {
  if (!input || (input.action !== 'authorize' && input.action !== 'revoke')) {
    throw new Error('Invalid connector action')
  }
  return connectorPath(scope, input.release, input.connector, input.action)
}

export async function runConnectorAction(
  scope: ReleaseScope,
  input: SaaSConnectorAction,
  authorization: string,
  openExternal: (url: string) => Promise<void>,
  post: (route: string, headers: Record<string, string>) => Promise<unknown>
) {
  const route = actionPath(scope, input)
  if (input.action === 'authorize') {
    const parsed = new URL(route, 'https://zeroth.invalid')
    await openExternal(parsed.pathname + parsed.search)
  } else {
    await post(route, { Authorization: authorization })
  }
}

// Never accept a host, tenant, membership or department from the local tool.
export function installedConnectorPath(scope: ReleaseScope, path: string) {
  const match = local.exec(path)
  if (!match || !match[1].startsWith(scope.prefix)) {return}
  const [, profile, release, connector] = match
  const receipt = installedForProfile(scope, profile)?.receipt
  if (receipt?.release_id !== release || !receipt.manifest.connectors.some(row => row.id === connector)) {return}
  return connectorPath(scope, release, connector, 'mcp')
}
