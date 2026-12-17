import assert from 'node:assert/strict'
import { generateKeyPairSync, randomUUID, sign } from 'node:crypto'
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync
} from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { zipSync } from 'fflate'
import { afterEach, test, vi } from 'vitest'

import { createReleaseCatalog } from './saas-catalog'
import {
  canonicalReleaseManifest,
  digest,
  installedCopy,
  installedForProfile,
  installRelease,
  type ReleaseScope,
  rollbackRelease,
  type SaaSReleaseManifest,
  updateRelease,
  validateReleasePath,
  verifyPreview,
  verifyReleaseArchive,
  verifyReleaseManifest
} from './saas-release'

const fixture = JSON.parse(
  readFileSync(new URL('../../../saas/docs/fixtures/release-v1.json', import.meta.url), 'utf8')
)
const manifest: SaaSReleaseManifest = fixture.manifest
const keys = { [manifest.key_id]: fixture.public_key }
const archive = Buffer.from(fixture.zip_base64, 'base64')
const model = manifest.model_preference!
const row = {
  ...manifest,
  id: manifest.release_id,
  created_at: '2026-12-16T00:00:00Z',
  manifest
}
const roots: string[] = []

function owner(): ReleaseScope {
  const hermesHome = mkdtempSync(path.join(os.tmpdir(), 'm11-'))
  roots.push(hermesHome)
  return {
    hermesHome,
    user_id: randomUUID(),
    tenant_id: manifest.tenant_id,
    department_id: manifest.department_ids[0],
    membership_id: randomUUID(),
    prefix: 'saas-tenant-0123456789abcdef0123-'
  }
}

afterEach(() => {
  for (const root of roots.splice(0)) {
    rmSync(root, { recursive: true, force: true })
  }
})

function response(data: BodyInit = new Uint8Array(archive)) {
  return new Response(data, { headers: { 'X-Content-SHA256': manifest.sha256 } })
}

const download = async () => response()
const confirm = async () => undefined

function nextRelease() {
  const files = verifyReleaseArchive(manifest, archive)
  files['SOUL.md'] = Buffer.from('remote soul\n')
  const nextArchive = Buffer.from(zipSync(files))
  const nextManifest: SaaSReleaseManifest = {
    ...structuredClone(manifest),
    release_id: randomUUID(),
    version: 2,
    revision: 2,
    changes: '第二版更新',
    bytes: nextArchive.length,
    sha256: digest(nextArchive),
    files: Object.entries(files).map(([file, data]) => ({
      path: file,
      bytes: data.byteLength,
      sha256: digest(data)
    }))
  }
  return { manifest: nextManifest, archive: nextArchive }
}

function releaseResponse(bundle: ReturnType<typeof nextRelease>) {
  return new Response(bundle.archive, { headers: { 'X-Content-SHA256': bundle.manifest.sha256 } })
}

function signedNextRelease() {
  const bundle = nextRelease()
  const { privateKey, publicKey } = generateKeyPairSync('ed25519')
  const raw = Buffer.from(publicKey.export({ format: 'der', type: 'spki' })).subarray(-32)
  const signed: SaaSReleaseManifest = {
    ...bundle.manifest,
    key_id: digest(raw),
    signature: ''
  }
  signed.signature = sign(null, canonicalReleaseManifest(signed), privateKey).toString('base64')
  return {
    ...bundle,
    manifest: signed,
    keys: { [signed.key_id]: raw.toString('base64') },
    row: { ...signed, id: signed.release_id, created_at: '2026-12-17T00:00:00Z', manifest: signed }
  }
}

test('shared Ed25519 vectors distinguish bad signature from a valid signature over a wrong digest', () => {
  const verify = (data: SaaSReleaseManifest) =>
    verifyReleaseManifest(data, keys, manifest.tenant_id, manifest.release_id)
  verify(manifest)
  assert.throws(() => verify({ ...manifest, ...fixture.invalid[0].override }), /signature/)
  const wrong = { ...manifest, ...fixture.invalid[1].override }
  verify(wrong)
  assert.throws(() => verifyReleaseArchive(wrong, archive), /archive_digest/)
  assert.throws(() => verifyReleaseManifest(manifest, {}, manifest.tenant_id, manifest.release_id), /key_missing/)
  assert.throws(() => verify({ ...manifest, min_client_version: '500.0.0' }), /outdated/)
  assert.equal(Object.keys(verifyReleaseArchive(manifest, archive)).length, 3)
})

test('a valid signature cannot authorize a different tenant, department, template, release or version', () => {
  const scope = owner()
  for (const wrong of [{ tenant_id: randomUUID() }, { department_id: randomUUID() }]) {
    assert.throws(() => verifyPreview(manifest, keys, { ...scope, ...wrong }, row))
  }
  for (const wrong of [{ template_id: randomUUID() }, { version: 9 }, { revision: 2 }, { id: randomUUID() }]) {
    assert.throws(() => verifyPreview(manifest, keys, scope, { ...row, ...wrong }))
  }
})

test('only approved single level text files, including Chinese names, can enter a profile', () => {
  const dir = 'skills/' + manifest.skills[0].id + '/'
  validateReleasePath(dir + '拜访记录 模板.md')
  for (const entry of [
    '../auth.json',
    '/SOUL.md',
    dir + '..\\auth.md',
    dir + 'nested/a.txt',
    dir + 'USER.md',
    dir + 'NUL.txt',
    dir + 'memory.md',
    dir + '.env',
    'C:/data.txt',
    'skills/../a.md'
  ]) {
    assert.throws(() => validateReleasePath(entry), /path/)
  }
})

test('rejects missing, duplicate, oversized, additional, corrupt or truncated files', () => {
  for (const override of [{ sha256: '0'.repeat(64) }, { bytes: 2 }, { bytes: 999999 }, { path: '../config.yaml' }]) {
    const files = structuredClone(manifest.files)
    Object.assign(files[0], override)
    assert.throws(() => verifyReleaseArchive({ ...manifest, files }, archive))
  }
  for (const files of [manifest.files.slice(1), [...manifest.files, manifest.files[0]]]) {
    assert.throws(() => verifyReleaseArchive({ ...manifest, files }, archive))
  }
  const extra = zipSync({ ...verifyReleaseArchive(manifest, archive), 'auth.json': new Uint8Array() })
  assert.throws(() => verifyReleaseArchive({ ...manifest, bytes: extra.length, sha256: digest(extra) }, extra))
  assert.throws(() => verifyReleaseArchive(manifest, archive.subarray(1)), /digest/)
})

test('dependencies pin exact skill versions and cannot refer to an unversioned resource', () => {
  const skill = manifest.skills[0]
  const dependent = { ...skill, id: randomUUID(), version_id: randomUUID(), dependencies: [skill.version_id] }
  dependent.entry = 'skills/' + dependent.id + '/步骤.txt'
  const data = verifyReleaseArchive(manifest, archive)
  data[dependent.entry] = data[skill.entry]
  const bytes = zipSync(data)
  const bundle = {
    ...manifest,
    skills: [dependent, skill],
    bytes: bytes.length,
    sha256: digest(bytes),
    files: [
      ...manifest.files,
      { path: dependent.entry, bytes: data[skill.entry].length, sha256: digest(data[skill.entry]) }
    ]
  }
  verifyReleaseArchive(bundle, bytes)
  dependent.dependencies = [skill.id]
  assert.throws(() => verifyReleaseArchive(bundle, bytes), /dependency/)
  const invalid = structuredClone(manifest)
  invalid.connectors[0].tools = ['*']
  assert.throws(() => verifyReleaseArchive(invalid, archive), /connector/)
})

test('maps a case variant of the signed skill entry to a single Gateway entry without allowing a second one', async () => {
  const scope = owner()
  const bundle = structuredClone(manifest)
  const skill = bundle.skills[0]
  const files = verifyReleaseArchive(manifest, archive)
  const content = files[skill.entry]
  const descriptor = bundle.files.find(file => file.path === skill.entry)!
  delete files[skill.entry]
  skill.entry = 'skills/' + skill.id + '/skill.md'
  descriptor.path = skill.entry
  files[skill.entry] = content
  const bytes = zipSync(files)
  bundle.bytes = bytes.length
  bundle.sha256 = digest(bytes)
  const receive = async () => new Response(new Uint8Array(bytes), { headers: { 'X-Content-SHA256': bundle.sha256 } })
  const result = await installRelease(scope, bundle, model, receive, confirm)
  const dir = path.join(scope.hermesHome, 'profiles', result.profile, 'skills', skill.id)
  assert.deepEqual(readdirSync(dir), ['SKILL.md'])
  assert.equal(digest(readFileSync(path.join(dir, 'SKILL.md'))), descriptor.sha256)

  skill.entry = 'skills/' + skill.id + '/notes.txt'
  bundle.files.push({ ...descriptor, path: skill.entry })
  const ambiguous = zipSync({ ...files, [skill.entry]: content })
  assert.throws(
    () => verifyReleaseArchive({ ...bundle, bytes: ambiguous.length, sha256: digest(ambiguous) }, ambiguous),
    /skill_entry/
  )
})

test('adopted homes isolate personal state, persist attribution, and keep idempotent installs intact', async () => {
  const scope = owner()
  for (const file of ['.env', 'auth.json', 'config.yaml', 'memories/MEMORY.md', 'sessions/old', 'state.db']) {
    const target = path.join(scope.hermesHome, file)
    mkdirSync(path.dirname(target), { recursive: true })
    writeFileSync(target, 'personal')
  }
  const first = await installRelease(scope, manifest, model, download, confirm)
  assert.equal(first.existing, false)
  assert.match(first.profile, /^saas-tenant-[a-f0-9]{20}-[a-f0-9]{20}$/)
  const profile = path.join(scope.hermesHome, 'profiles', first.profile)
  const read = (file: string) => readFileSync(path.join(profile, file), 'utf8')
  assert.equal(read('auth.json'), '{}\n')
  assert.equal(read('.env'), '')
  assert.equal(JSON.parse(read('config.yaml')).model.default, model)
  assert.deepEqual(JSON.parse(read('config.yaml')).mcp_servers, {})
  assert.deepEqual(readdirSync(path.join(profile, 'sessions')), [])
  assert.deepEqual(readdirSync(path.join(profile, 'memories')), [])
  assert.equal(existsSync(path.join(profile, 'state.db')), false)
  assert.equal(readFileSync(path.join(scope.hermesHome, 'config.yaml'), 'utf8'), 'personal')
  assert.equal(digest(read(manifest.skills[0].entry)), manifest.files[2].sha256)
  const receipt = JSON.parse(read('saas-release.json'))
  assert.equal(receipt.manifest_sha256, verifyPreview(manifest, keys, scope, row))
  assert.equal(receipt.user_id, scope.user_id)
  assert.equal(receipt.membership_id, scope.membership_id)
  assert.equal(receipt.connection_id, 'local')
  assert.throws(() => installedCopy({ ...scope, user_id: randomUUID() }, manifest), /conflict/)
  writeFileSync(path.join(profile, 'SOUL.md'), 'local edits')
  const repeat = await installRelease(scope, manifest, model, async () => assert.fail('already installed'), confirm)
  assert.equal(repeat.profile, first.profile)
  assert.equal(repeat.existing, true)
  assert.equal(read('SOUL.md'), 'local edits')
  const sameName = { ...manifest, release_id: randomUUID(), template_id: randomUUID() }
  const other = await installRelease(scope, sameName, model, download, confirm)
  assert.notEqual(first.profile, other.profile)
})

test('interrupted streams, post-download revocation and damaged bytes leave no profile and permit retry', async () => {
  const scope = owner()
  for (const [receive, check] of [
    [async () => response(new Uint8Array(archive.subarray(0, 50))), confirm],
    [async () => response(new Uint8Array(archive.length)), confirm],
    [
      async () =>
        response(
          new ReadableStream({
            start(controller) {
              controller.error(new Error('interrupted'))
            }
          })
        ),
      confirm
    ],
    [
      download,
      async () => {
        throw new Error('withdrawn')
      }
    ]
  ] as const) {
    await assert.rejects(installRelease(scope, manifest, model, receive, check))
    assert.deepEqual(readdirSync(scope.hermesHome), ['profiles'])
    assert.equal(installedCopy(scope, manifest), undefined)
  }
  const result = await installRelease(scope, manifest, model, download, confirm)
  assert.equal(installedCopy(scope, manifest)?.profile, result.profile)
})

test('failed disk write or competing folder cannot remove a working copy', async () => {
  const scope = owner()
  const old = await installRelease(scope, manifest, model, download, confirm)
  const next = { ...manifest, release_id: randomUUID() }
  const destination = path.join(
    scope.hermesHome,
    'profiles',
    scope.prefix + digest('release:' + next.release_id).slice(0, 20)
  )
  await assert.rejects(
    installRelease(
      scope,
      next,
      model,
      async () => {
        const temp = readdirSync(scope.hermesHome).find(dir => dir.startsWith('.saas-release-'))!
        writeFileSync(path.join(scope.hermesHome, temp, 'profile'), 'occupied')
        return response()
      },
      confirm
    )
  )
  assert.equal(installedCopy(scope, manifest)?.profile, old.profile)
  assert.ok(!existsSync(destination))
  await assert.rejects(
    installRelease(scope, next, model, download, async () => {
      mkdirSync(destination)
      writeFileSync(path.join(destination, 'SOUL.md'), 'existing')
    }),
    /conflict/
  )
  assert.equal(readFileSync(path.join(destination, 'SOUL.md'), 'utf8'), 'existing')
  assert.equal(installedCopy(scope, manifest)?.profile, old.profile)
})

function service() {
  const scope = owner()
  const models = { models: [model], labels: { [model]: 'Flash' }, default: model }
  const get = vi.fn(async (route: string) => {
    if (route.endsWith('/release-keys')) {
      return keys
    }
    if (route.includes('/models?')) {
      return models
    }
    assert.ok(route.includes('department_id=' + scope.department_id))
    if (route.includes('/catalog?')) {
      return { items: [row], next_cursor: null }
    }
    return manifest
  })
  const guard = vi.fn()
  const fetchZip = vi.fn(download)
  const catalog = createReleaseCatalog(async () => ({
    scope,
    guard,
    get: get as <T>(url: string) => Promise<T>,
    download: fetchZip
  }))
  return { ...catalog, models, scope, get, guard, fetchZip }
}

function updateService() {
  const scope = owner()
  const next = signedNextRelease()
  const models = { models: [model], labels: { [model]: 'Flash' }, default: model }
  const allKeys = { ...keys, ...next.keys }
  const get = vi.fn(async (route: string) => {
    if (route.endsWith('/release-keys')) {
      return allKeys
    }
    if (route.includes('/models?')) {
      return models
    }
    if (route.includes('/catalog?')) {
      return { items: [next.row], next_cursor: null }
    }
    if (route.includes('/releases/' + next.manifest.release_id + '/manifest')) {
      return next.manifest
    }
    if (route.includes('/releases/' + manifest.release_id + '/manifest')) {
      return manifest
    }
    return next.manifest
  })
  const guard = vi.fn()
  const fetchZip = vi.fn(async (route: string) =>
    route.includes(next.manifest.release_id) ? releaseResponse(next) : response()
  )
  const catalog = createReleaseCatalog(async () => ({
    scope,
    guard,
    get: get as <T>(url: string) => Promise<T>,
    download: fetchZip
  }))
  return { ...catalog, models, scope, next, get, guard, fetchZip }
}

test('catalog exposes tools without connection URL, forwards cursors and deduplicates installs', async () => {
  const app = service()
  const cursor = randomUUID()
  const page = await app.catalog(cursor)
  const item = page.items[0]
  assert.ok(!JSON.stringify(item).includes(manifest.connectors[0].url))
  assert.equal(item.connectors[0].tools[0], 'customer.read')
  assert.ok(app.get.mock.calls[0][0].includes('cursor=' + cursor))
  const input = { id: item.id, manifest_sha256: item.manifest_sha256 }
  await assert.rejects(app.install({ ...input, manifest_sha256: '0'.repeat(64) }), /changed/)
  const [a, b] = await Promise.all([app.install(input), app.install(input)])
  assert.equal(a.profile, b.profile)
  assert.equal(app.fetchZip.mock.calls.length, 1)
  assert.equal((await app.catalog()).items[0].profile, a.profile)
  assert.equal((await app.catalog()).items[0].installedModel, model)
})

test('ignores renderer tenant fields, declines unauthorized models and stops on a workspace switch', async () => {
  const app = service()
  const item = (await app.catalog()).items[0]
  const input = { id: item.id, manifest_sha256: item.manifest_sha256, tenant_id: randomUUID() }
  app.models.models = []
  await assert.rejects(app.install(input), /model_denied/)
  app.models.models = ['allowed']
  await assert.rejects(app.install(input), /model_denied/)
  assert.equal(app.fetchZip.mock.calls.length, 0)
  app.fetchZip.mockImplementation(async () => {
    app.guard.mockImplementation(() => {
      throw new Error('space switched')
    })
    return response()
  })
  await assert.rejects(app.install({ ...input, model: 'allowed' }), /release_scope_changed/)
  assert.equal(installedCopy(app.scope, manifest), undefined)
  assert.ok(app.get.mock.calls.every(([route]) => !route.includes(input.tenant_id)))
})

test('persists a permitted substitute across refresh and duplicate installs, without leaking disk paths', async () => {
  const app = service()
  const item = (await app.catalog()).items[0]
  const input = { id: item.id, manifest_sha256: item.manifest_sha256, model: 'alternative' }
  app.models.models = ['alternative']
  app.fetchZip.mockRejectedValueOnce(Object.assign(new Error('private disk location'), { code: 'ENOSPC' }))
  await assert.rejects(app.install(input), { message: 'release_disk_failed' })
  assert.equal(installedCopy(app.scope, manifest), undefined)
  const saved = await app.install(input)
  assert.equal(saved.model, 'alternative')
  assert.equal((await app.catalog()).items[0].installedModel, 'alternative')
  app.models.models.push(model)
  const duplicate = await app.install({ ...input, model })
  assert.equal(duplicate.existing, true)
  assert.equal(duplicate.model, saved.model)
  assert.equal(app.fetchZip.mock.calls.length, 2)
})

test('rechecks model access after transfer before the staged folder becomes visible', async () => {
  const app = service()
  const item = (await app.catalog()).items[0]
  app.fetchZip.mockImplementationOnce(async () => {
    app.models.models = []
    return response()
  })
  await assert.rejects(app.install({ id: item.id, manifest_sha256: item.manifest_sha256 }), /model_denied/)
  assert.equal(installedCopy(app.scope, manifest), undefined)
  assert.deepEqual(readdirSync(app.scope.hermesHome), ['profiles'])
})

test('catalog revalidates a v2 release and refuses to publish after model access is withdrawn', async () => {
  const app = updateService()
  const installed = await app.install({
    id: manifest.release_id,
    manifest_sha256: digest(canonicalReleaseManifest(manifest))
  })
  const input = {
    id: app.next.manifest.release_id,
    manifest_sha256: digest(canonicalReleaseManifest(app.next.manifest)),
    profile: installed.profile
  }
  const updated = await app.update(input)
  assert.equal(updated.status, 'updated')

  const withdrawn = updateService()
  const old = await withdrawn.install({
    id: manifest.release_id,
    manifest_sha256: digest(canonicalReleaseManifest(manifest))
  })
  withdrawn.fetchZip.mockImplementationOnce(async () => {
    withdrawn.models.models = []
    return releaseResponse(withdrawn.next)
  })
  await assert.rejects(
    withdrawn.update({
      id: withdrawn.next.manifest.release_id,
      manifest_sha256: digest(canonicalReleaseManifest(withdrawn.next.manifest)),
      profile: old.profile
    }),
    /model_denied/
  )
  assert.equal(
    JSON.parse(
      readFileSync(path.join(withdrawn.scope.hermesHome, 'profiles', old.profile, 'saas-release.json'), 'utf8')
    ).version,
    1
  )
})

test('catalog refuses rollback when the target release is no longer downloadable', async () => {
  const app = updateService()
  const installed = await app.install({
    id: manifest.release_id,
    manifest_sha256: digest(canonicalReleaseManifest(manifest))
  })
  const input = {
    id: app.next.manifest.release_id,
    manifest_sha256: digest(canonicalReleaseManifest(app.next.manifest)),
    profile: installed.profile
  }
  await app.update(input)
  const originalGet = app.get.getMockImplementation()!
  app.get.mockImplementation(async (route: string) => {
    if (route.includes('/releases/' + manifest.release_id + '/manifest')) {
      throw Object.assign(new Error('not found'), { status: 404 })
    }
    return originalGet(route)
  })
  await assert.rejects(
    app.rollback({ profile: installed.profile, release_id: manifest.release_id }),
    /release_rollback_missing/
  )
})

test('previews conflicts without changing v1, updates in place, and preserves personal state', async () => {
  const scope = owner()
  const first = await installRelease(scope, manifest, model, download, confirm)
  const profile = path.join(scope.hermesHome, 'profiles', first.profile)
  writeFileSync(path.join(profile, 'SOUL.md'), 'local soul\n')
  writeFileSync(
    path.join(profile, 'config.yaml'),
    JSON.stringify({ model: { default: model }, mcp_servers: { crm: { token: 'old' } } })
  )
  writeFileSync(path.join(profile, 'sessions', 'existing.json'), 'session')
  writeFileSync(path.join(profile, 'memories', 'MEMORY.md'), 'memory')
  writeFileSync(path.join(profile, 'workspace', 'notes.txt'), 'workspace')
  const bundle = nextRelease()
  const current = installedForProfile(scope, first.profile)!
  let confirmed = 0
  const conflict = await updateRelease(
    scope,
    current,
    bundle.manifest,
    model,
    async () => releaseResponse(bundle),
    async () => {
      confirmed++
    }
  )
  assert.equal(conflict.status, 'conflict')
  assert.equal(confirmed, 0)
  assert.equal(readFileSync(path.join(profile, 'SOUL.md'), 'utf8'), 'local soul\n')
  assert.equal(JSON.parse(readFileSync(path.join(profile, 'saas-release.json'), 'utf8')).version, 1)

  const applied = await updateRelease(
    scope,
    current,
    bundle.manifest,
    model,
    async () => releaseResponse(bundle),
    async () => {
      confirmed++
    },
    { 'SOUL.md': 'local' }
  )
  assert.equal(applied.status, 'updated')
  assert.equal(confirmed, 1)
  assert.equal(readFileSync(path.join(profile, 'SOUL.md'), 'utf8'), 'local soul\n')
  assert.equal(readFileSync(path.join(profile, 'sessions', 'existing.json'), 'utf8'), 'session')
  assert.equal(readFileSync(path.join(profile, 'memories', 'MEMORY.md'), 'utf8'), 'memory')
  assert.equal(readFileSync(path.join(profile, 'workspace', 'notes.txt'), 'utf8'), 'workspace')
  assert.deepEqual(JSON.parse(readFileSync(path.join(profile, 'config.yaml'), 'utf8')).mcp_servers, {})
  assert.equal(JSON.parse(readFileSync(path.join(profile, 'saas-release.json'), 'utf8')).version, 2)
})

test('rolls back only after the target release remains authorized and resets MCP grants', async () => {
  const scope = owner()
  const first = await installRelease(scope, manifest, model, download, confirm)
  const profile = path.join(scope.hermesHome, 'profiles', first.profile)
  writeFileSync(path.join(profile, 'sessions', 'existing.json'), 'session')
  const bundle = nextRelease()
  const current = installedForProfile(scope, first.profile)!
  const applied = await updateRelease(
    scope,
    current,
    bundle.manifest,
    model,
    async () => releaseResponse(bundle),
    confirm
  )
  assert.equal(applied.status, 'updated')
  const latest = installedForProfile(scope, first.profile)!
  const target = latest.receipt.history?.[0]
  assert.ok(target)
  writeFileSync(
    path.join(profile, 'config.yaml'),
    JSON.stringify({ model: { default: model }, mcp_servers: { crm: {} } })
  )
  const rolledBack = await rollbackRelease(scope, latest, target!, model, confirm)
  assert.equal(rolledBack.status, 'rolled_back')
  assert.equal(JSON.parse(readFileSync(path.join(profile, 'saas-release.json'), 'utf8')).version, 1)
  assert.equal(readFileSync(path.join(profile, 'sessions', 'existing.json'), 'utf8'), 'session')
  assert.deepEqual(JSON.parse(readFileSync(path.join(profile, 'config.yaml'), 'utf8')).mcp_servers, {})
})

test('keeps v1 usable after an interrupted v2 update and recovers a displaced profile journal', async () => {
  const scope = owner()
  const first = await installRelease(scope, manifest, model, download, confirm)
  const current = installedForProfile(scope, first.profile)!
  const bundle = nextRelease()
  await assert.rejects(
    updateRelease(
      scope,
      current,
      bundle.manifest,
      model,
      async () => {
        throw new Error('network interrupted')
      },
      confirm
    ),
    /network interrupted/
  )
  assert.equal(JSON.parse(readFileSync(path.join(current.directory, 'saas-release.json'), 'utf8')).version, 1)

  const displacedRoot = mkdtempSync(path.join(scope.hermesHome, '.saas-recovery-'))
  const displaced = path.join(displacedRoot, 'previous-profile')
  renameSync(current.directory, displaced)
  writeFileSync(
    path.join(scope.hermesHome, '.saas-update-journal.json'),
    JSON.stringify({ directory: current.directory, stage: path.join(displacedRoot, 'missing-stage'), displaced })
  )
  assert.equal(installedCopy(scope, manifest)?.profile, first.profile)
  assert.equal(existsSync(path.join(scope.hermesHome, '.saas-update-journal.json')), false)
})
