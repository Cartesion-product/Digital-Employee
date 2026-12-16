import type {
  SaaSCatalogItem,
  SaaSCatalogResponse,
  SaaSInstallRequest,
  SaaSInstallResult,
  SaaSReleasePreview
} from './saas-account-types'
import {
  canonicalReleaseManifest,
  digest,
  installedCopy,
  installRelease,
  type ReleaseScope,
  type SaaSReleaseManifest,
  verifyPreview,
  verifyReleaseManifest
} from './saas-release'

interface Access {
  scope: ReleaseScope
  guard: () => void
  get: <T>(route: string) => Promise<T>
  download: (route: string) => Promise<Response>
}

type Models = Pick<SaaSCatalogResponse, 'models' | 'default' | 'labels'>
type Page = { items: (SaaSCatalogItem & { manifest: SaaSReleaseManifest })[]; next_cursor: string | null }
const id = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/

function endpoints(scope: ReleaseScope) {
  const base = '/api/v1/tenants/' + encodeURIComponent(scope.tenant_id)
  const department = 'department_id=' + encodeURIComponent(scope.department_id)
  return {
    catalog: base + '/catalog?' + department + '&include_manifest=true&limit=30',
    keys: base + '/release-keys',
    models: '/api/v1/models?tenant_id=' + encodeURIComponent(scope.tenant_id),
    release: (release: string, action: 'manifest' | 'download') =>
      base + '/releases/' + release + '/' + action + '?' + department
  }
}

function preview(
  row: Page['items'][number],
  keys: Record<string, string>,
  scope: ReleaseScope,
  clientVersion: string
): SaaSReleasePreview {
  const { manifest, ...item } = row
  try {
    const hash = verifyPreview(manifest, keys, scope, item, clientVersion)
    const installed = installedCopy(scope, manifest)
    return {
      ...item,
      manifest_sha256: hash,
      profile: installed?.profile,
      installedModel: installed?.model,
      skills: manifest.skills.map(skill => skill.name + ' · ' + skill.version),
      connectors: manifest.connectors.map(({ name, authorization, tools }) => ({ name, authorization, tools }))
    }
  } catch (error) {
    return {
      ...item,
      manifest_sha256: '',
      skills: [],
      connectors: [],
      error: error instanceof Error && error.message.startsWith('release_') ? error.message : 'release_manifest_invalid'
    }
  }
}

export function createReleaseCatalog(access: () => Promise<Access>, clientVersion = '0.0.0') {
  const pending = new Map<string, Promise<SaaSInstallResult>>()

  async function catalog(cursor?: unknown): Promise<SaaSCatalogResponse> {
    if (cursor !== undefined && (typeof cursor !== 'string' || !id.test(cursor))) {
      throw new Error('release_cursor_invalid')
    }
    const { scope, get, guard } = await access()
    const routes = endpoints(scope)
    const [page, keys, models] = await Promise.all([
      get<Page>(routes.catalog + (cursor ? '&cursor=' + cursor : '')),
      get<Record<string, string>>(routes.keys),
      get<Models>(routes.models)
    ])
    guard()
    return {
      ...models,
      items: page.items.map(row => preview(row, keys, scope, clientVersion)),
      next_cursor: page.next_cursor
    }
  }

  async function perform(api: Access, input: SaaSInstallRequest) {
    const { scope, get, guard, download } = api
    const routes = endpoints(scope)
    const detail = routes.release(input.id, 'manifest')
    const [manifest, keys, models] = await Promise.all([
      get<SaaSReleaseManifest>(detail),
      get<Record<string, string>>(routes.keys),
      get<Models>(routes.models)
    ])
    guard()
    verifyReleaseManifest(manifest, keys, scope.tenant_id, input.id, clientVersion)
    if (
      digest(canonicalReleaseManifest(manifest)) !== input.manifest_sha256 ||
      !manifest.department_ids.includes(scope.department_id)
    ) {
      throw new Error('release_changed')
    }
    const model = input.model || manifest.model_preference || models.default
    if (!models.models.length || !models.models.includes(model)) {
      throw new Error('release_model_denied')
    }
    return installRelease(
      scope,
      manifest,
      model,
      () => download(routes.release(input.id, 'download')),
      async () => {
        guard()
        // Re-check access after the stream and disk writes. A transfer, key
        // rotation or withdrawal while downloading must prevent publication.
        const current = await access()
        guard()
        if (current.scope.prefix !== scope.prefix || current.scope.department_id !== scope.department_id) {
          throw new Error('release_scope_changed')
        }
        const [latest, allowed, trusted] = await Promise.all([
          current.get<SaaSReleaseManifest>(detail),
          current.get<Models>(routes.models),
          current.get<Record<string, string>>(routes.keys)
        ])
        verifyReleaseManifest(latest, trusted, scope.tenant_id, input.id, clientVersion)
        if (digest(canonicalReleaseManifest(latest)) !== input.manifest_sha256) {
          throw new Error('release_changed')
        }
        if (!allowed.models.includes(model)) {
          throw new Error('release_model_denied')
        }
        current.guard()
        guard()
      }
    )
  }

  async function install(value?: unknown) {
    const input = value as SaaSInstallRequest
    if (
      !input ||
      typeof input.id !== 'string' ||
      !id.test(input.id) ||
      typeof input.manifest_sha256 !== 'string' ||
      !/^[a-f0-9]{64}$/.test(input.manifest_sha256) ||
      (input.model !== undefined && typeof input.model !== 'string')
    ) {
      throw new Error('release_changed')
    }
    const api = await access()
    const key = [api.scope.prefix, api.scope.department_id, input.id, input.manifest_sha256].join('/')
    const running = pending.get(key)
    if (running) {
      return running
    }
    const operation = perform(api, input)
      .catch((error: unknown) => {
        // IPC errors are visible to the renderer. Do not send local paths or server details.
        const message = error instanceof Error ? error.message : ''
        if (/^(release_[a-z_]+|saas_account_unavailable)$/.test(message)) {
          throw new Error(message)
        }
        if (error && typeof error === 'object' && 'code' in error && /^(E[A-Z]+)$/.test(String(error.code))) {
          throw new Error('release_disk_failed')
        }
        if (/abort|network|timeout|terminated/i.test(message)) {
          throw new Error('release_download_interrupted')
        }
        throw new Error('release_scope_changed')
      })
      .finally(() => pending.delete(key))
    pending.set(key, operation)
    return operation
  }

  return { catalog, install }
}
