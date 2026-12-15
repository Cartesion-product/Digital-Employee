import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'

import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { createSaaSWorkspaceStorage, saasWorkspaceKey } from './saas-workspace'

const origin = 'http://127.0.0.1:8014'
const alice = {
  id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
  email: 'alice@example.com',
  personal_workspace_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaab'
}
const bob = {
  id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
  email: 'bob@example.com',
  personal_workspace_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbc'
}

describe('local SaaS workspaces', () => {
  let root: string
  let legacy: string
  const keyA = saasWorkspaceKey(origin, alice)
  const keyB = saasWorkspaceKey(origin, bob)
  const boot = () => createSaaSWorkspaceStorage(root, legacy)

  beforeEach(() => {
    root = mkdtempSync(path.join(tmpdir(), 'hermes-saas-workspace-test-'))
    legacy = path.join(root, 'legacy')
    mkdirSync(path.join(legacy, 'profiles', 'research'), { recursive: true })
    writeFileSync(path.join(legacy, 'profiles', 'research', 'SOUL.md'), 'Original research profile')
  })

  afterEach(() => {
    rmSync(root, { recursive: true, force: true })
  })

  it('keeps the boot scope immutable and restores the legacy home only to its confirmed owner', () => {
    const guest = boot()
    expect(guest.hermesHome).not.toBe(legacy)
    guest.activate(keyA)
    expect(guest.inspect(keyA)).toBe('restart-required')

    const first = boot()
    expect(first.inspect(keyA)).toBe('legacy-available')
    expect(first.hermesHome).not.toBe(legacy)
    first.decide(keyA, true)
    expect(first.inspect(keyA)).toBe('restart-required')
    expect(() => first.decide(keyA, true)).toThrow()

    const adopted = boot()
    expect(adopted.inspect(keyA)).toBe('ready')
    expect(adopted.hermesHome).toBe(legacy)
    expect(readFileSync(path.join(adopted.hermesHome, 'profiles', 'research', 'SOUL.md'), 'utf8')).toBe(
      'Original research profile'
    )
    adopted.deactivate()
    expect(adopted.inspect(keyA)).toBe('restart-required')

    boot().activate(keyB)
    const other = boot()
    expect(other.scope).not.toBe(adopted.scope)
    expect(other.hermesHome).not.toBe(legacy)
    expect(other.inspect(keyB)).toBe('ready')
    expect(() => other.decide(keyB, true)).toThrow()

    other.activate(keyA)
    const restored = boot()
    expect(restored.scope).toBe(adopted.scope)
    expect(restored.hermesHome).toBe(legacy)
  })

  it('records separation without assigning or moving the original data', () => {
    boot().activate(keyA)
    const first = boot()
    mkdirSync(first.scope, { recursive: true })
    first.decide(keyA, false)
    expect(boot().inspect(keyA)).toBe('ready')
    expect(boot().hermesHome).not.toBe(legacy)
    first.activate(keyB)
    expect(boot().inspect(keyB)).toBe('legacy-available')
    expect(readFileSync(path.join(legacy, 'profiles', 'research', 'SOUL.md'), 'utf8')).toBe('Original research profile')
  })

  it('keys ownership by service, user and workspace', () => {
    expect(saasWorkspaceKey(origin, { ...alice, email: bob.email })).toBe(keyA)
    expect(saasWorkspaceKey('https://example.com', alice)).not.toBe(keyA)
    expect(saasWorkspaceKey(origin, { ...alice, personal_workspace_id: bob.personal_workspace_id })).not.toBe(keyA)
    expect(() => saasWorkspaceKey(origin, { ...alice, id: '..' })).toThrow()
  })

  it('preserves a previously opened personal home when legacy data appears later', () => {
    const emptyLegacy = path.join(root, 'late-legacy')
    createSaaSWorkspaceStorage(root, emptyLegacy).activate(keyA)
    const first = createSaaSWorkspaceStorage(root, emptyLegacy)
    expect(first.inspect(keyA)).toBe('ready')
    mkdirSync(emptyLegacy)
    writeFileSync(path.join(emptyLegacy, 'SOUL.md'), 'New CLI data')
    const restored = createSaaSWorkspaceStorage(root, emptyLegacy)
    expect(restored.inspect(keyA)).toBe('ready')
    expect(restored.hermesHome).toBe(first.hermesHome)
    expect(() => restored.decide(keyA, true)).toThrow()
  })
})
