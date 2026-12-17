import type {
  SaaSCatalogItem,
  SaaSCatalogResponse,
  SaaSInstallRequest,
  SaaSInstallResult,
  SaaSReleasePreview,
  SaaSUpdateRequest,
  SaaSUpdateResult
} from './saas-account-types'
import { connectorPath } from './saas-connector'
import {
  canonicalReleaseManifest,
  digest,
  installedCopy,
  installedForProfile,
  installedForTemplate,
  installRelease,
  type ReleaseScope,
  rollbackRelease,
  type SaaSReleaseManifest,
  updateRelease,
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

function isNotFound(error: unknown): boolean {
  return !!error && typeof error === 'object' && 'status' in error && error.status === 404
}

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
    const current = installedForTemplate(scope, manifest.template_id)
    const installed =
      current?.receipt.release_id === manifest.release_id || !current ? installedCopy(scope, manifest) : undefined
    const exact = current?.receipt.release_id === manifest.release_id ? current : undefined
    return {
      ...item,
      manifest_sha256: hash,
      profile: exact?.profile ?? installed?.profile,
      installedModel: current?.receipt.model ?? installed?.model,
      installedVersion: current?.receipt.version,
      updateAvailable: current ? manifest.version > current.receipt.version : false,
      previousVersion: exact?.receipt.history?.[0]?.version,
      previousReleaseId: exact?.receipt.history?.[0]?.release_id,
      skills: manifest.skills.map(skill => skill.name + ' · ' + skill.version),
      connectors: manifest.connectors.map(({ id, name, authorization, tools }) => ({ id, name, authorization, tools }))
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

type Connector = SaaSReleasePreview['connectors'][number]
type Status = Pick<Connector, 'state' | 'expires_at'> & { connector_id: string }

// Only query verified release references. A live status can never replace signed tool lists.
async function loadStatuses(items: SaaSReleasePreview[], scope: ReleaseScope, get: Access['get']) {
  const rows = items.flatMap(item => item.connectors.map(connector => ({ release: item.id, connector })))
  async function worker() {
    for (let row = rows.pop(); row; row = rows.pop()) {
      const { release, connector } = row
      try {
        const live = await get<Status>(connectorPath(scope, release, connector.id, 'status'))
        if (live.connector_id !== connector.id) {throw new Error('Invalid connector')}
        connector.state = live.state ?? 'unknown'
        connector.expires_at = live.expires_at
      } catch {
        connector.state = 'unknown'
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(6, rows.length) }, worker))
}

export function createReleaseCatalog(access: () => Promise<Access>, clientVersion = '0.0.0') {
  const pending = new Map<string, Promise<SaaSInstallResult>>()
  const pendingUpdates = new Map<string, Promise<SaaSUpdateResult>>()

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
    const items = page.items.map(row => preview(row, keys, scope, clientVersion))
    await loadStatuses(items, scope, get)
    guard()
    return {
      ...models,
      items,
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

  async function verifyUpdateAccess(
    api: Access,
    input: SaaSUpdateRequest,
    current: ReturnType<typeof installedForTemplate>,
    manifest: SaaSReleaseManifest,
    model: string
  ) {
    const { scope, get, guard } = api
    guard()
    const latest = await get<SaaSReleaseManifest>(endpoints(scope).release(input.id, 'manifest'))
    const [keys, models] = await Promise.all([
      get<Record<string, string>>(endpoints(scope).keys),
      get<Models>(endpoints(scope).models)
    ])
    guard()
    verifyReleaseManifest(latest, keys, scope.tenant_id, input.id, clientVersion)
    if (
      digest(canonicalReleaseManifest(latest)) !== input.manifest_sha256 ||
      latest.template_id !== manifest.template_id ||
      latest.version !== manifest.version ||
      !latest.department_ids.includes(scope.department_id) ||
      !current ||
      current.profile !== input.profile ||
      current.receipt.template_id !== manifest.template_id ||
      current.receipt.version >= latest.version
    ) {
      throw new Error('release_changed')
    }
    if (!models.models.includes(model)) {
      throw new Error('release_model_denied')
    }
    return { latest, models }
  }

  async function performUpdate(api: Access, input: SaaSUpdateRequest): Promise<SaaSUpdateResult> {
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
    if (digest(canonicalReleaseManifest(manifest)) !== input.manifest_sha256) {
      throw new Error('release_changed')
    }
    const current = installedForTemplate(scope, manifest.template_id)
    if (!current || current.profile !== input.profile || manifest.version <= current.receipt.version) {
      throw new Error('release_update_not_newer')
    }
    const model = input.model || current.receipt.model || manifest.model_preference || models.default
    if (!models.models.length || !models.models.includes(model)) {
      throw new Error('release_model_denied')
    }
    return updateRelease(
      scope,
      current,
      manifest,
      model,
      () => download(routes.release(input.id, 'download')),
      async () => {
        const fresh = await access()
        if (
          fresh.scope.prefix !== scope.prefix ||
          fresh.scope.tenant_id !== scope.tenant_id ||
          fresh.scope.membership_id !== scope.membership_id ||
          fresh.scope.department_id !== scope.department_id
        ) {
          throw new Error('release_scope_changed')
        }
        const freshCurrent = installedForTemplate(fresh.scope, manifest.template_id)
        const checked = await verifyUpdateAccess(fresh, input, freshCurrent, manifest, model)
        fresh.guard()
        guard()
        if (checked.latest.release_id !== manifest.release_id) {
          throw new Error('release_changed')
        }
      },
      input.resolutions
    )
  }

  async function performRollback(
    api: Access,
    input: { profile: string; release_id?: string; model?: string }
  ): Promise<SaaSUpdateResult> {
    const { scope, get, guard } = api
    const current = installedForProfile(scope, input.profile)
    const target = current?.receipt.history?.find(item => !input.release_id || item.release_id === input.release_id)
    if (!current || !target) {
      throw new Error('release_rollback_missing')
    }
    const routes = endpoints(scope)
    let remote: SaaSReleaseManifest
    try {
      remote = await get<SaaSReleaseManifest>(routes.release(target.release_id, 'manifest'))
    } catch (error) {
      if (isNotFound(error)) {
        throw new Error('release_rollback_missing')
      }
      throw error
    }
    const [keys, models] = await Promise.all([get<Record<string, string>>(routes.keys), get<Models>(routes.models)])
    guard()
    try {
      verifyReleaseManifest(remote, keys, scope.tenant_id, target.release_id, clientVersion)
    } catch {
      throw new Error('release_rollback_missing')
    }
    if (
      remote.template_id !== current.receipt.template_id ||
      remote.version !== target.version ||
      digest(canonicalReleaseManifest(remote)) !== target.manifest_sha256 ||
      !remote.department_ids.includes(scope.department_id)
    ) {
      throw new Error('release_rollback_missing')
    }
    const model = input.model || current.receipt.model || remote.model_preference || models.default
    if (!models.models.length || !models.models.includes(model)) {
      throw new Error('release_model_denied')
    }
    const verifiedTarget = { ...target, manifest: remote }
    return rollbackRelease(scope, current, verifiedTarget, model, async () => {
      const fresh = await access()
      if (
        fresh.scope.prefix !== scope.prefix ||
        fresh.scope.tenant_id !== scope.tenant_id ||
        fresh.scope.membership_id !== scope.membership_id ||
        fresh.scope.department_id !== scope.department_id
      ) {
        throw new Error('release_scope_changed')
      }
      const stillCurrent = installedForProfile(fresh.scope, input.profile)
      if (
        !stillCurrent ||
        stillCurrent.receipt.release_id !== current.receipt.release_id ||
        stillCurrent.receipt.version !== current.receipt.version
      ) {
        throw new Error('release_scope_changed')
      }
      try {
        const [latest, trusted, allowed] = await Promise.all([
          fresh.get<SaaSReleaseManifest>(endpoints(fresh.scope).release(target.release_id, 'manifest')),
          fresh.get<Record<string, string>>(endpoints(fresh.scope).keys),
          fresh.get<Models>(endpoints(fresh.scope).models)
        ])
        verifyReleaseManifest(latest, trusted, fresh.scope.tenant_id, target.release_id, clientVersion)
        if (
          latest.template_id !== current.receipt.template_id ||
          latest.version !== target.version ||
          digest(canonicalReleaseManifest(latest)) !== target.manifest_sha256 ||
          !latest.department_ids.includes(fresh.scope.department_id)
        ) {
          throw new Error('release_rollback_missing')
        }
        if (!allowed.models.includes(model)) {
          throw new Error('release_model_denied')
        }
      } catch (error) {
        if (
          error instanceof Error &&
          (error.message === 'release_model_denied' || error.message === 'release_rollback_missing')
        ) {
          throw error
        }
        if (isNotFound(error)) {
          throw new Error('release_rollback_missing')
        }
        throw error
      }
      fresh.guard()
      guard()
    })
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

  async function update(value?: unknown): Promise<SaaSUpdateResult> {
    const input = value as SaaSUpdateRequest
    if (
      !input ||
      typeof input.id !== 'string' ||
      !id.test(input.id) ||
      typeof input.manifest_sha256 !== 'string' ||
      !/^[a-f0-9]{64}$/.test(input.manifest_sha256) ||
      typeof input.profile !== 'string' ||
      input.profile.length < 1 ||
      input.profile.length > 128 ||
      (input.model !== undefined && typeof input.model !== 'string') ||
      (input.resolutions !== undefined &&
        (typeof input.resolutions !== 'object' ||
          input.resolutions === null ||
          Object.values(input.resolutions).some(value => value !== 'local' && value !== 'release')))
    ) {
      throw new Error('release_changed')
    }
    const api = await access()
    const key = [api.scope.prefix, api.scope.department_id, input.profile, input.id, input.manifest_sha256].join('/')
    const running = pendingUpdates.get(key)
    if (running) {
      return running
    }
    const operation = performUpdate(api, input)
      .catch((error: unknown) => {
        const message = error instanceof Error ? error.message : ''
        if (/^(release_[a-z_]+|saas_account_unavailable)$/.test(message)) {
          throw new Error(message)
        }
        if (error && typeof error === 'object' && 'code' in error && /^(E[A-Z]+)$/.test(String(error.code))) {
          throw new Error('release_update_disk_failed')
        }
        if (isNotFound(error)) {
          throw new Error('release_changed')
        }
        if (/abort|network|timeout|terminated/i.test(message)) {
          throw new Error('release_download_interrupted')
        }
        throw new Error('release_scope_changed')
      })
      .finally(() => pendingUpdates.delete(key))
    pendingUpdates.set(key, operation)
    return operation
  }

  async function rollback(value?: unknown): Promise<SaaSUpdateResult> {
    const input = value as { profile: string; release_id?: string; model?: string }
    if (
      !input ||
      typeof input.profile !== 'string' ||
      input.profile.length < 1 ||
      input.profile.length > 128 ||
      (input.release_id !== undefined && (typeof input.release_id !== 'string' || !id.test(input.release_id))) ||
      (input.model !== undefined && typeof input.model !== 'string')
    ) {
      throw new Error('release_rollback_missing')
    }
    const api = await access()
    return performRollback(api, input).catch((error: unknown) => {
      const message = error instanceof Error ? error.message : ''
      if (/^(release_[a-z_]+|saas_account_unavailable)$/.test(message)) {
        throw new Error(message)
      }
      if (isNotFound(error)) {
        throw new Error('release_rollback_missing')
      }
      if (error && typeof error === 'object' && 'code' in error && /^(E[A-Z]+)$/.test(String(error.code))) {
        throw new Error('release_update_disk_failed')
      }
      throw new Error('release_scope_changed')
    })
  }

  return { catalog, install, update, rollback }
}
