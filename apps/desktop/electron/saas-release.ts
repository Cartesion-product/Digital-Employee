import { createHash, createPublicKey, verify } from 'node:crypto'
import {
  cpSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync
} from 'node:fs'
import { open, readFile } from 'node:fs/promises'
import path from 'node:path'

import { unzipSync } from 'fflate'
import { gt, parse } from 'semver'

import type {
  SaaSCatalogItem,
  SaaSInstallResult,
  SaaSUpdateConflict,
  SaaSUpdateResolution,
  SaaSUpdateResult
} from './saas-account-types'

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i
const SHA256 = /^[a-f0-9]{64}$/i
const MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
const PUBLIC_KEY_DER_PREFIX = '302a300506032b6570032100'

export interface SaaSReleaseManifest {
  schema_version: number
  min_client_version: string
  tenant_id: string
  release_id: string
  template_id: string
  revision: number
  draft_id: string
  name: string
  version: number
  changes: string
  department_ids: string[]
  model_preference: string | null
  skills: { id: string; version_id: string; version: string; name: string; entry: string; dependencies: string[] }[]
  connectors: {
    id: string
    version_id: string
    version: string
    name: string
    authorization: string
    url: string
    tools: string[]
  }[]
  files: { path: string; bytes: number; sha256: string }[]
  bytes: number
  sha256: string
  key_id: string
  algorithm: string
  signature: string
}

function fail(message: string): never {
  throw new Error(message)
}

export function digest(value: string | Uint8Array): string {
  return createHash('sha256').update(value).digest('hex')
}

function canonical(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value)
  }
  if (Array.isArray(value)) {
    return '[' + value.map(canonical).join(',') + ']'
  }
  return (
    '{' +
    Object.keys(value as Record<string, unknown>)
      .sort()
      .map(key => JSON.stringify(key) + ':' + canonical((value as Record<string, unknown>)[key]))
      .join(',') +
    '}'
  )
}

export function canonicalReleaseManifest(manifest: SaaSReleaseManifest): Buffer {
  const { signature: _signature, ...payload } = manifest
  return Buffer.from(canonical(payload), 'utf8')
}

function isBase64(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && /^[A-Za-z0-9+/]+={0,2}$/.test(value)
}

function checkIdentity(manifest: SaaSReleaseManifest, tenantId: string, releaseId: string) {
  if (
    !manifest ||
    manifest.schema_version !== 1 ||
    manifest.algorithm !== 'Ed25519' ||
    !UUID.test(tenantId) ||
    !UUID.test(releaseId) ||
    manifest.tenant_id !== tenantId ||
    manifest.release_id !== releaseId ||
    !UUID.test(manifest.template_id) ||
    !UUID.test(manifest.draft_id) ||
    !Number.isSafeInteger(manifest.version) ||
    manifest.version < 1 ||
    !Number.isSafeInteger(manifest.revision) ||
    manifest.revision < 1 ||
    !Array.isArray(manifest.department_ids) ||
    !manifest.department_ids.length ||
    manifest.department_ids.some(id => !UUID.test(id))
  ) {
    fail('release_manifest_invalid')
  }
}

function checkMetadata(manifest: SaaSReleaseManifest, clientVersion: string) {
  if (
    typeof manifest.name !== 'string' ||
    !manifest.name.trim() ||
    manifest.name.length > 100 ||
    typeof manifest.changes !== 'string' ||
    manifest.changes.length > 8000 ||
    (manifest.model_preference !== null && typeof manifest.model_preference !== 'string') ||
    !Number.isInteger(manifest.bytes) ||
    manifest.bytes < 0 ||
    manifest.bytes > MAX_ARCHIVE_BYTES ||
    !SHA256.test(manifest.sha256) ||
    !isBase64(manifest.signature) ||
    typeof manifest.key_id !== 'string' ||
    typeof manifest.min_client_version !== 'string' ||
    !parse(manifest.min_client_version)
  ) {
    fail('release_manifest_invalid')
  }
  if (!parse(clientVersion) || gt(manifest.min_client_version, clientVersion)) {
    fail('release_client_outdated')
  }
}

type ReleaseSkill = SaaSReleaseManifest['skills'][number]
type ReleaseConnector = SaaSReleaseManifest['connectors'][number]

function validResource(resource: ReleaseSkill | ReleaseConnector): boolean {
  return (
    !!resource &&
    UUID.test(resource.id) &&
    UUID.test(resource.version_id) &&
    typeof resource.name === 'string' &&
    typeof resource.version === 'string'
  )
}

function validSkill(skill: ReleaseSkill): boolean {
  return (
    validResource(skill) &&
    typeof skill.entry === 'string' &&
    Array.isArray(skill.dependencies) &&
    skill.dependencies.every(id => UUID.test(id))
  )
}

function validConnector(connector: ReleaseConnector): boolean {
  return (
    validResource(connector) &&
    ['employee', 'proxy'].includes(connector.authorization) &&
    typeof connector.url === 'string' &&
    Array.isArray(connector.tools) &&
    connector.tools.every(tool => typeof tool === 'string' && tool.length <= 96)
  )
}

function checkResources(manifest: SaaSReleaseManifest) {
  if (
    !Array.isArray(manifest.files) ||
    manifest.files.length < 2 ||
    manifest.files.length > 2 + 64 * 16 ||
    !Array.isArray(manifest.skills) ||
    manifest.skills.length > 64 ||
    !manifest.skills.every(validSkill) ||
    !Array.isArray(manifest.connectors) ||
    manifest.connectors.length > 64 ||
    !manifest.connectors.every(validConnector)
  ) {
    fail('release_manifest_invalid')
  }
}

export function verifyReleaseManifest(
  manifest: SaaSReleaseManifest,
  publicKeys: Record<string, string>,
  tenantId: string,
  releaseId: string,
  clientVersion = '0.0.0'
): void {
  checkIdentity(manifest, tenantId, releaseId)
  checkMetadata(manifest, clientVersion)
  checkResources(manifest)
  const encodedKey = publicKeys[manifest.key_id]
  if (!isBase64(encodedKey)) {
    fail('release_manifest_key_missing')
  }
  const rawKey = Buffer.from(encodedKey, 'base64')
  if (digest(rawKey) !== manifest.key_id) {
    fail('release_manifest_key_missing')
  }
  const signature = Buffer.from(manifest.signature, 'base64')
  if (rawKey.length !== 32 || signature.length !== 64) {
    fail('release_manifest_signature_invalid')
  }
  try {
    const key = createPublicKey({
      key: Buffer.concat([Buffer.from(PUBLIC_KEY_DER_PREFIX, 'hex'), rawKey]),
      format: 'der',
      type: 'spki'
    })
    if (!verify(null, canonicalReleaseManifest(manifest), key, signature)) {
      fail('release_manifest_signature_invalid')
    }
  } catch {
    fail('release_manifest_signature_invalid')
  }
}

const maxSkillSize = 512 * 1024

export function validateReleasePath(value: string): void {
  if (value === 'SOUL.md' || value === 'TASKS.md') {
    return
  }
  const [root, id, filename, extra] = value.split('/')
  if (
    root !== 'skills' ||
    !UUID.test(id) ||
    !filename ||
    extra !== undefined ||
    !/^[\p{L}\p{N}_-][\p{L}\p{N}_ .-]{0,90}\.(md|txt)$/iu.test(filename) ||
    filename.includes('..') ||
    /^(?:con|prn|aux|nul|com\d|lpt\d) *\./i.test(filename) ||
    /^(memory|user)\.md$/i.test(filename)
  ) {
    fail('release_path_invalid')
  }
}

function indexFiles(manifest: SaaSReleaseManifest, skills: Map<string, ReleaseSkill>) {
  const expected = new Map<string, SaaSReleaseManifest['files'][number]>()
  const names = new Set<string>()
  const sizes = new Map<string, number>()
  for (const entry of manifest.files) {
    if (
      !entry ||
      typeof entry.path !== 'string' ||
      !Number.isSafeInteger(entry.bytes) ||
      entry.bytes < 0 ||
      entry.bytes > maxSkillSize ||
      !SHA256.test(entry.sha256)
    ) {
      fail('release_file_manifest_invalid')
    }
    validateReleasePath(entry.path)
    const name = entry.path.normalize('NFC').toLowerCase()
    if (names.has(name)) {
      fail('release_file_duplicate')
    }
    names.add(name)
    if (entry.path.startsWith('skills/')) {
      const id = entry.path.split('/')[1]
      const skill = skills.get(id)
      if (!skill || (name.endsWith('/skill.md') && entry.path !== skill.entry)) {
        fail('release_skill_entry_invalid')
      }
      const size = (sizes.get(id) ?? 0) + entry.bytes
      if (size > maxSkillSize) {
        fail('release_archive_expanded_too_large')
      }
      sizes.set(id, size)
    }
    expected.set(entry.path, entry)
  }
  if (!expected.get('SOUL.md')?.bytes || !expected.get('TASKS.md')?.bytes) {
    fail('release_file_list_invalid')
  }
  return expected
}

function checkConnectors(connectors: ReleaseConnector[]) {
  for (const server of connectors) {
    if (
      !/^https?:\/\/[a-z0-9.-]+(?::\d+)?(?:\/[\w./-]*)?$/i.test(server.url) ||
      !URL.canParse(server.url) ||
      (server.url.startsWith('http:') && new URL(server.url).hostname !== '127.0.0.1') ||
      !server.name.trim() ||
      !server.version ||
      !server.tools.length ||
      server.tools.length > 64 ||
      new Set(server.tools).size !== server.tools.length ||
      server.tools.some(t => !/^[\w][\w.-]{0,95}$/.test(t))
    ) {
      fail('release_connector_invalid')
    }
  }
}

function checkContents(manifest: SaaSReleaseManifest) {
  const skills = new Map(manifest.skills.map(skill => [skill.id, skill]))
  const versions = new Set(manifest.skills.map(skill => skill.version_id))
  if (skills.size !== manifest.skills.length || versions.size !== skills.size) {
    fail('release_skill_duplicate')
  }
  const expected = indexFiles(manifest, skills)
  for (const skill of manifest.skills) {
    if (
      !skill.entry.startsWith('skills/' + skill.id + '/') ||
      !expected.get(skill.entry)?.bytes ||
      !skill.name.trim() ||
      !skill.version
    ) {
      fail('release_skill_entry_invalid')
    }
    // The publisher pins resource_versions.id, not the unversioned resource id.
    if (skill.dependencies.some(dep => !versions.has(dep) || dep === skill.version_id)) {
      fail('release_dependency_missing')
    }
  }
  checkConnectors(manifest.connectors)
  return expected
}

export function verifyReleaseArchive(manifest: SaaSReleaseManifest, archive: Uint8Array): Record<string, Uint8Array> {
  if (
    archive.byteLength !== manifest.bytes ||
    archive.byteLength > MAX_ARCHIVE_BYTES ||
    digest(archive) !== manifest.sha256
  ) {
    fail('release_archive_digest_invalid')
  }
  const expected = checkContents(manifest)
  const seen = new Set<string>()
  let files: Record<string, Uint8Array>
  try {
    files = unzipSync(archive, {
      filter: entry => {
        const descriptor = expected.get(entry.name)
        // Throw on surplus/duplicate ZIP entries. Filtering them out would
        // accept an archive whose complete inventory differs from the signature.
        if (!descriptor || seen.has(entry.name) || entry.originalSize !== descriptor.bytes) {
          fail('release_file_list_invalid')
        }
        seen.add(entry.name)
        return true
      }
    })
  } catch {
    fail('release_archive_invalid')
  }
  if (seen.size !== expected.size) {
    fail('release_file_list_invalid')
  }
  for (const [name, descriptor] of expected) {
    const data = files[name]
    if (!data || data.byteLength !== descriptor.bytes || digest(data) !== descriptor.sha256) {
      fail('release_file_digest_invalid')
    }
  }
  return files
}

export type ReleaseScope = {
  user_id: string
  tenant_id: string
  membership_id: string
  department_id: string
  prefix: string
  hermesHome: string
}

export type ReleaseHistory = {
  version: number
  release_id: string
  manifest_sha256: string
  snapshot: string
  manifest: SaaSReleaseManifest
}

type ReleaseReceipt = {
  user_id: string
  tenant_id: string
  membership_id: string
  department_id: string
  template_id: string
  release_id: string
  version: number
  manifest_sha256: string
  connection_id: 'local'
  profile: string
  model?: string | null
  installed_at: string
  manifest: SaaSReleaseManifest
  history?: ReleaseHistory[]
}

export type InstalledRelease = { profile: string; directory: string; receipt: ReleaseReceipt }

export function verifyPreview(
  manifest: SaaSReleaseManifest,
  keys: Record<string, string>,
  scope: ReleaseScope,
  item: SaaSCatalogItem,
  clientVersion?: string
): string {
  verifyReleaseManifest(manifest, keys, scope.tenant_id, item.id, clientVersion)
  if (
    !manifest.department_ids.includes(scope.department_id) ||
    manifest.template_id !== item.template_id ||
    manifest.version !== item.version ||
    manifest.revision !== item.revision ||
    manifest.name !== item.name ||
    manifest.model_preference !== item.model_preference ||
    manifest.changes !== item.changes ||
    manifest.bytes !== item.bytes ||
    manifest.sha256 !== item.sha256
  ) {
    fail('release_changed')
  }
  checkContents(manifest)
  return digest(canonicalReleaseManifest(manifest))
}

function targetFor(scope: ReleaseScope, manifest: SaaSReleaseManifest) {
  if (
    !UUID.test(scope.user_id) ||
    !UUID.test(scope.membership_id) ||
    !UUID.test(manifest.release_id) ||
    !/^saas-tenant-[a-f0-9]{20}-$/.test(scope.prefix) ||
    manifest.tenant_id !== scope.tenant_id ||
    !manifest.department_ids.includes(scope.department_id)
  ) {
    fail('release_install_scope_invalid')
  }
  const profile = scope.prefix + digest('release:' + manifest.release_id).slice(0, 20)
  const directory = path.join(scope.hermesHome, 'profiles', profile)
  return { profile, directory }
}

function profileRoot(scope: ReleaseScope) {
  return path.join(scope.hermesHome, 'profiles')
}

function managedDiskPath(directory: string, relative: string) {
  return path.join(directory, relative.replace(/\/skill\.md$/i, '/SKILL.md'))
}

function readReceipt(directory: string, profile: string): ReleaseReceipt | undefined {
  try {
    const receipt = JSON.parse(readFileSync(path.join(directory, 'saas-release.json'), 'utf8')) as ReleaseReceipt
    if (
      !receipt ||
      typeof receipt.user_id !== 'string' ||
      typeof receipt.tenant_id !== 'string' ||
      typeof receipt.membership_id !== 'string' ||
      typeof receipt.department_id !== 'string' ||
      typeof receipt.template_id !== 'string' ||
      typeof receipt.release_id !== 'string' ||
      !Number.isSafeInteger(receipt.version) ||
      typeof receipt.manifest_sha256 !== 'string' ||
      receipt.profile !== profile ||
      !receipt.manifest ||
      receipt.manifest.release_id !== receipt.release_id ||
      receipt.manifest.template_id !== receipt.template_id ||
      receipt.manifest.version !== receipt.version
    ) {
      return undefined
    }
    return receipt
  } catch {
    return undefined
  }
}

function recoverUpdate(scope: ReleaseScope) {
  const journal = path.join(scope.hermesHome, '.saas-update-journal.json')
  if (!existsSync(journal)) {
    return
  }
  try {
    const record = JSON.parse(readFileSync(journal, 'utf8')) as {
      directory: string
      stage: string
      displaced: string
    }
    const directory = path.resolve(record.directory)
    const home = path.resolve(scope.hermesHome) + path.sep
    if (
      !directory.startsWith(path.resolve(profileRoot(scope)) + path.sep) ||
      !path.resolve(record.stage).startsWith(home) ||
      !path.resolve(record.displaced).startsWith(home)
    ) {
      throw new Error('release_update_journal_invalid')
    }
    if (!existsSync(directory) && existsSync(record.stage)) {
      renameSync(record.stage, directory)
    } else if (!existsSync(directory) && existsSync(record.displaced)) {
      renameSync(record.displaced, directory)
    }
    if (existsSync(record.stage)) {
      rmSync(record.stage, { recursive: true, force: true })
    }
    if (existsSync(record.displaced)) {
      rmSync(record.displaced, { recursive: true, force: true })
    }
    rmSync(journal, { force: true })
  } catch {
    throw new Error('release_update_recovery_required')
  }
}

function installedReleases(scope: ReleaseScope): InstalledRelease[] {
  recoverUpdate(scope)
  const root = profileRoot(scope)
  if (!existsSync(root)) {
    return []
  }
  const releases: InstalledRelease[] = []
  for (const profile of readdirSync(root)) {
    if (!profile.startsWith(scope.prefix)) {
      continue
    }
    const directory = path.join(root, profile)
    const stat = lstatSync(directory, { throwIfNoEntry: false })
    if (!stat?.isDirectory() || stat.isSymbolicLink()) {
      continue
    }
    const receipt = readReceipt(directory, profile)
    if (
      receipt &&
      receipt.user_id === scope.user_id &&
      receipt.tenant_id === scope.tenant_id &&
      receipt.membership_id === scope.membership_id &&
      receipt.department_id === scope.department_id
    ) {
      releases.push({ profile, directory, receipt })
    }
  }
  return releases.sort(
    (left, right) => right.receipt.version - left.receipt.version || left.profile.localeCompare(right.profile)
  )
}

export function installedForTemplate(scope: ReleaseScope, templateId: string): InstalledRelease | undefined {
  return installedReleases(scope).find(item => item.receipt.template_id === templateId)
}

export function installedForProfile(scope: ReleaseScope, profile: string): InstalledRelease | undefined {
  return installedReleases(scope).find(item => item.profile === profile)
}

function installedForManifest(scope: ReleaseScope, manifest: SaaSReleaseManifest): InstalledRelease | undefined {
  return installedReleases(scope).find(
    item =>
      item.receipt.template_id === manifest.template_id &&
      item.receipt.release_id === manifest.release_id &&
      item.receipt.manifest_sha256 === digest(canonicalReleaseManifest(manifest))
  )
}

export function installedCopy(scope: ReleaseScope, manifest: SaaSReleaseManifest): SaaSInstallResult | undefined {
  const existing = installedForManifest(scope, manifest)
  if (existing) {
    return {
      profile: existing.profile,
      existing: true,
      model: typeof existing.receipt.model === 'string' ? existing.receipt.model : undefined
    }
  }
  const { profile, directory } = targetFor(scope, manifest)
  const stat = lstatSync(directory, { throwIfNoEntry: false })
  if (!stat) {
    return
  }
  if (!stat.isDirectory()) {
    fail('release_profile_conflict')
  }
  // A colliding folder is user data even if its receipt cannot be read.
  fail('release_profile_conflict')
}

async function downloadArchive(response: Response, file: string, manifest: SaaSReleaseManifest) {
  const length = response.headers.get('content-length')
  if (
    !response.body ||
    (length !== null && Number(length) !== manifest.bytes) ||
    response.headers.get('x-content-sha256') !== manifest.sha256
  ) {
    await response.body?.cancel()
    fail('release_archive_digest_invalid')
  }
  const out = await open(file, 'wx', 0o600)
  const reader = response.body.getReader()
  let bytes = 0
  try {
    while (true) {
      const chunk = await reader.read()
      if (chunk.done) {
        break
      }
      bytes += chunk.value.byteLength
      if (bytes > manifest.bytes || bytes > MAX_ARCHIVE_BYTES) {
        fail('release_archive_digest_invalid')
      }
      await out.writeFile(chunk.value)
    }
    if (bytes !== manifest.bytes) {
      fail('release_download_interrupted')
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    await out.close()
  }
  return readFile(file)
}

function writeReleaseFiles(
  directory: string,
  manifest: SaaSReleaseManifest,
  files: Record<string, Uint8Array>,
  scope: ReleaseScope,
  profile: string,
  model: string | null,
  flag: 'wx' | 'w' = 'wx',
  history?: ReleaseHistory[]
) {
  function write(relative: string, data: Uint8Array | string) {
    const destination = path.join(directory, relative)
    mkdirSync(path.dirname(destination), { recursive: true, mode: 0o700 })
    writeFileSync(destination, data, { mode: 0o600, flag })
  }
  for (const [name, data] of Object.entries(files)) {
    // Preserve the signed path in the receipt but use a single canonical
    // filename for discovery on both case-sensitive and Windows filesystems.
    write(name.replace(/\/skill\.md$/i, '/SKILL.md'), data)
  }
  for (const skill of manifest.skills) {
    // The publisher also accepts a .txt or differently named entry. Expose
    // exactly that entry to the Gateway's SKILL.md discovery convention.
    const index = 'skills/' + skill.id + '/SKILL.md'
    if (skill.entry.toLowerCase() !== index.toLowerCase()) {
      write(index, files[skill.entry])
    }
  }
  for (const name of ['skills', 'sessions', 'memories', 'workspace', 'home']) {
    mkdirSync(path.join(directory, name), { recursive: true, mode: 0o700 })
  }
  write('auth.json', '{}\n')
  write('.env', '')
  write('.no-bundled-skills', '')
  // Managed MCP servers come from the receipt at runtime. Keep credentials and endpoints out of config.
  write(
    'config.yaml',
    JSON.stringify({
      model: model ? { default: model, provider: 'custom' } : {},
      mcp_servers: {}
    })
  )
  write(
    'profile.yaml',
    JSON.stringify({
      display_name: manifest.name + ' · v' + manifest.version,
      description: manifest.changes
    })
  )
  write(
    'saas-release.json',
    JSON.stringify({
      user_id: scope.user_id,
      tenant_id: scope.tenant_id,
      membership_id: scope.membership_id,
      department_id: scope.department_id,
      template_id: manifest.template_id,
      release_id: manifest.release_id,
      version: manifest.version,
      manifest_sha256: digest(canonicalReleaseManifest(manifest)),
      connection_id: 'local',
      profile,
      model,
      installed_at: new Date().toISOString(),
      manifest,
      history
    })
  )
}

function populate(
  directory: string,
  manifest: SaaSReleaseManifest,
  files: Record<string, Uint8Array>,
  scope: ReleaseScope,
  profile: string,
  model: string | null
) {
  writeReleaseFiles(directory, manifest, files, scope, profile, model)
}

export async function installRelease(
  scope: ReleaseScope,
  manifest: SaaSReleaseManifest,
  model: string | null,
  download: () => Promise<Response>,
  confirm: () => Promise<void>
): Promise<SaaSInstallResult> {
  const { profile, directory } = targetFor(scope, manifest)
  const parent = path.dirname(directory)
  mkdirSync(parent, { recursive: true, mode: 0o700 })
  if (!lstatSync(parent).isDirectory()) {
    fail('release_profile_conflict')
  }
  const installed = installedCopy(scope, manifest)
  if (installed) {
    return installed
  }
  // Stage outside profiles so the Gateway cannot enumerate incomplete data.
  const temporary = mkdtempSync(path.join(scope.hermesHome, '.saas-release-'))
  const staged = path.join(temporary, 'profile')
  try {
    const archive = await downloadArchive(await download(), path.join(temporary, 'release.zip'), manifest)
    populate(staged, manifest, verifyReleaseArchive(manifest, archive), scope, profile, model)
    await confirm()
    const concurrent = installedCopy(scope, manifest)
    if (concurrent) {
      return concurrent
    }
    renameSync(staged, directory)
    return { profile, existing: false, model: model ?? undefined }
  } finally {
    // Never remove the target: a racing install may own it.
    rmSync(temporary, { recursive: true, force: true, maxRetries: 3 })
  }
}

function fileHash(directory: string, relative: string): string | null {
  const file = managedDiskPath(directory, relative)
  const stat = lstatSync(file, { throwIfNoEntry: false })
  if (!stat || !stat.isFile() || stat.isSymbolicLink()) {
    return null
  }
  return digest(readFileSync(file))
}

function fileDescriptors(manifest: SaaSReleaseManifest) {
  return new Map(manifest.files.map(file => [file.path.normalize('NFC').toLowerCase(), file]))
}

function rollbackSnapshot(scope: ReleaseScope, relative: string) {
  if (typeof relative !== 'string' || !relative) {
    fail('release_rollback_missing')
  }
  const root = path.resolve(scope.hermesHome, '.saas-history') + path.sep
  const snapshot = path.resolve(scope.hermesHome, relative)
  if (!snapshot.startsWith(root)) {
    fail('release_rollback_missing')
  }
  return snapshot
}

function updatePlan(
  current: InstalledRelease,
  next: SaaSReleaseManifest,
  files: Record<string, Uint8Array>,
  resolutions: Record<string, SaaSUpdateResolution> = {}
) {
  const oldFiles = fileDescriptors(current.receipt.manifest)
  const newFiles = fileDescriptors(next)
  const keys = new Set([...oldFiles.keys(), ...newFiles.keys()])
  const choices = new Map<string, SaaSUpdateResolution>()
  const conflicts: SaaSUpdateConflict[] = []
  for (const key of keys) {
    const oldFile = oldFiles.get(key)
    const newFile = newFiles.get(key)
    const relative = newFile?.path ?? oldFile!.path
    const base = oldFile?.sha256 ?? null
    const release = newFile?.sha256 ?? null
    const local = fileHash(current.directory, relative)
    let choice: SaaSUpdateResolution | undefined
    if (!oldFile) {
      choice = local === null || local === release ? 'release' : undefined
    } else if (!newFile) {
      choice = local === null || local === base ? 'release' : undefined
    } else if (local === base) {
      choice = 'release'
    } else if (release === base || local === release) {
      choice = 'local'
    }
    const selected = resolutions[relative] ?? resolutions[key]
    if (!choice && selected) {
      if (selected === 'release' || selected === 'local') {
        choice = selected
      }
    }
    if (!choice) {
      conflicts.push({ path: relative, base_sha256: base, local_sha256: local, release_sha256: release })
    } else {
      choices.set(key, choice)
    }
  }
  return { choices, conflicts, files }
}

function writeUpdateMetadata(
  directory: string,
  scope: ReleaseScope,
  profile: string,
  manifest: SaaSReleaseManifest,
  model: string | null,
  history: ReleaseHistory[]
) {
  writeFileSync(
    path.join(directory, 'config.yaml'),
    JSON.stringify({ model: model ? { default: model, provider: 'custom' } : {}, mcp_servers: {} }),
    { mode: 0o600 }
  )
  writeFileSync(
    path.join(directory, 'profile.yaml'),
    JSON.stringify({ display_name: manifest.name + ' · v' + manifest.version, description: manifest.changes }),
    { mode: 0o600 }
  )
  const receipt: ReleaseReceipt = {
    user_id: scope.user_id,
    tenant_id: scope.tenant_id,
    membership_id: scope.membership_id,
    department_id: scope.department_id,
    template_id: manifest.template_id,
    release_id: manifest.release_id,
    version: manifest.version,
    manifest_sha256: digest(canonicalReleaseManifest(manifest)),
    connection_id: 'local',
    profile,
    model,
    installed_at: new Date().toISOString(),
    manifest,
    history
  }
  writeFileSync(path.join(directory, 'saas-release.json'), JSON.stringify(receipt), { mode: 0o600 })
}

function replaceManagedFiles(
  stage: string,
  current: InstalledRelease,
  next: SaaSReleaseManifest,
  files: Record<string, Uint8Array>,
  choices: Map<string, SaaSUpdateResolution>
) {
  const oldFiles = fileDescriptors(current.receipt.manifest)
  const newFiles = fileDescriptors(next)
  for (const [key, choice] of choices) {
    if (choice !== 'release') {
      continue
    }
    const descriptor = newFiles.get(key)
    const relative = descriptor?.path ?? oldFiles.get(key)!.path
    const target = managedDiskPath(stage, relative)
    if (!descriptor) {
      rmSync(target, { force: true })
      continue
    }
    mkdirSync(path.dirname(target), { recursive: true, mode: 0o700 })
    writeFileSync(target, files[descriptor.path], { mode: 0o600 })
  }
}

async function swapUpdatedProfile(
  scope: ReleaseScope,
  current: InstalledRelease,
  stage: string,
  next: SaaSReleaseManifest,
  model: string | null
) {
  const temporary = path.dirname(stage)
  const displaced = path.join(temporary, 'previous-profile')
  const journal = path.join(scope.hermesHome, '.saas-update-journal.json')
  writeFileSync(journal, JSON.stringify({ directory: current.directory, stage, displaced }), { mode: 0o600 })
  try {
    renameSync(current.directory, displaced)
    renameSync(stage, current.directory)
    rmSync(displaced, { recursive: true, force: true })
    rmSync(journal, { force: true })
    return { profile: current.profile, version: next.version, model: model ?? undefined } as const
  } catch {
    if (!existsSync(current.directory) && existsSync(displaced)) {
      renameSync(displaced, current.directory)
    }
    throw new Error('release_update_disk_failed')
  } finally {
    rmSync(temporary, { recursive: true, force: true, maxRetries: 3 })
  }
}

export async function updateRelease(
  scope: ReleaseScope,
  current: InstalledRelease,
  manifest: SaaSReleaseManifest,
  model: string | null,
  download: () => Promise<Response>,
  confirm: () => Promise<void>,
  resolutions: Record<string, SaaSUpdateResolution> = {}
): Promise<SaaSUpdateResult> {
  if (manifest.template_id !== current.receipt.template_id || manifest.version <= current.receipt.version) {
    fail('release_update_not_newer')
  }
  const temporary = mkdtempSync(path.join(scope.hermesHome, '.saas-update-'))
  try {
    const archive = await downloadArchive(await download(), path.join(temporary, 'release.zip'), manifest)
    const plan = updatePlan(current, manifest, verifyReleaseArchive(manifest, archive), resolutions)
    if (plan.conflicts.length) {
      return { status: 'conflict', profile: current.profile, conflicts: plan.conflicts }
    }
    await confirm()
    const historyRoot = path.join(scope.hermesHome, '.saas-history', current.profile)
    const snapshot = path.join(historyRoot, Date.now() + '-v' + current.receipt.version)
    mkdirSync(historyRoot, { recursive: true, mode: 0o700 })
    cpSync(current.directory, snapshot, { recursive: true, errorOnExist: true })
    const history = [
      {
        version: current.receipt.version,
        release_id: current.receipt.release_id,
        manifest_sha256: current.receipt.manifest_sha256,
        snapshot: path.relative(scope.hermesHome, snapshot).replaceAll(path.sep, '/'),
        manifest: current.receipt.manifest
      },
      ...(current.receipt.history ?? [])
    ]
    const stage = path.join(temporary, 'profile')
    cpSync(current.directory, stage, { recursive: true, errorOnExist: true })
    replaceManagedFiles(stage, current, manifest, plan.files, plan.choices)
    writeUpdateMetadata(stage, scope, current.profile, manifest, model, history)
    return {
      status: 'updated',
      ...(await swapUpdatedProfile(scope, current, stage, manifest, model))
    }
  } finally {
    rmSync(temporary, { recursive: true, force: true, maxRetries: 3 })
  }
}

export async function rollbackRelease(
  scope: ReleaseScope,
  current: InstalledRelease,
  target: ReleaseHistory,
  model: string | null,
  confirm: () => Promise<void>
): Promise<SaaSUpdateResult> {
  const snapshot = rollbackSnapshot(scope, target.snapshot)
  if (!existsSync(snapshot)) {
    fail('release_rollback_missing')
  }
  await confirm()
  const temporary = mkdtempSync(path.join(scope.hermesHome, '.saas-update-'))
  try {
    const historyRoot = path.join(scope.hermesHome, '.saas-history', current.profile)
    const currentSnapshot = path.join(historyRoot, Date.now() + '-v' + current.receipt.version)
    mkdirSync(historyRoot, { recursive: true, mode: 0o700 })
    cpSync(current.directory, currentSnapshot, { recursive: true, errorOnExist: true })
    const stage = path.join(temporary, 'profile')
    cpSync(current.directory, stage, { recursive: true, errorOnExist: true })
    const oldFiles = fileDescriptors(current.receipt.manifest)
    const targetFiles = fileDescriptors(target.manifest)
    for (const [key, descriptor] of oldFiles) {
      if (!targetFiles.has(key)) {
        rmSync(managedDiskPath(stage, descriptor.path), { force: true })
      }
    }
    for (const descriptor of target.manifest.files) {
      const source = managedDiskPath(snapshot, descriptor.path)
      const destination = managedDiskPath(stage, descriptor.path)
      mkdirSync(path.dirname(destination), { recursive: true, mode: 0o700 })
      try {
        writeFileSync(destination, readFileSync(source), { mode: 0o600 })
      } catch {
        fail('release_rollback_missing')
      }
    }
    const history = [
      {
        version: current.receipt.version,
        release_id: current.receipt.release_id,
        manifest_sha256: current.receipt.manifest_sha256,
        snapshot: path.relative(scope.hermesHome, currentSnapshot).replaceAll(path.sep, '/'),
        manifest: current.receipt.manifest
      },
      ...(current.receipt.history ?? []).filter(item => item.release_id !== target.release_id)
    ]
    writeUpdateMetadata(stage, scope, current.profile, target.manifest, model, history)
    return {
      status: 'rolled_back',
      ...(await swapUpdatedProfile(scope, current, stage, target.manifest, model))
    }
  } finally {
    rmSync(temporary, { recursive: true, force: true, maxRetries: 3 })
  }
}
