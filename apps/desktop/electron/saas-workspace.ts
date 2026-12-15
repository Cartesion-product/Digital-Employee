import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync } from 'node:fs'
import path from 'node:path'

import { writeSecretFileAtomic } from './hardening'
import type { SaaSAccount, SaaSWorkspace } from './saas-account-types'

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i
const KEY = /^[a-f0-9]{64}$/

export function saasWorkspaceKey(origin: string, account: SaaSAccount): string {
  if (!UUID.test(account.id) || !UUID.test(account.personal_workspace_id)) {
    throw new Error('Invalid SaaS workspace identity')
  }
  return createHash('sha256')
    .update(JSON.stringify([origin, account.id, account.personal_workspace_id]))
    .digest('hex')
}

function readKey(file: string): string | null {
  try {
    const key = readFileSync(file, 'utf8').trim()
    if (!KEY.test(key)) {
      throw new Error('Invalid SaaS workspace record')
    }
    return key
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return null
    }
    throw error
  }
}

export function createSaaSWorkspaceStorage(root: string, legacyHome: string) {
  const activeFile = path.join(root, 'saas-active-workspace')
  const ownerFile = path.join(root, 'saas-legacy-owner')
  const bootKey = readKey(activeFile)
  const legacyOwner = readKey(ownerFile)
  const scope = path.join(root, 'saas-workspaces', bootKey ?? 'signed-out')
  const hermesHome = bootKey !== null && bootKey === legacyOwner ? legacyHome : path.join(scope, 'hermes-home')

  function inspect(key: string): SaaSWorkspace {
    const owner = readKey(ownerFile)
    const active = readKey(activeFile)
    if (active !== key || bootKey !== key || (owner === key && hermesHome !== legacyHome)) {
      return 'restart-required'
    }
    if (owner !== null || existsSync(path.join(scope, 'keep-separate'))) {
      return 'ready'
    }
    const hasLegacyData =
      ['config.yaml', 'state.db', 'SOUL.md', 'sessions', 'memories', 'memory', '.env', 'auth.json'].some(name =>
        existsSync(path.join(legacyHome, name))
      ) || hasProfiles(legacyHome)
    if (hasLegacyData) {
      return 'legacy-available'
    }
    // Once an empty account home is opened, later CLI data must not replace it.
    keepSeparate()
    return 'ready'
  }

  function keepSeparate() {
    mkdirSync(scope, { recursive: true })
    writeSecretFileAtomic(path.join(scope, 'keep-separate'), '1')
  }

  function deactivate() {
    rmSync(activeFile, { force: true })
  }

  function activate(key: string) {
    if (readKey(activeFile) !== key) {
      writeSecretFileAtomic(activeFile, key)
    }
  }

  function decide(key: string, adopt: boolean) {
    if (inspect(key) !== 'legacy-available') {
      throw new Error('The legacy workspace is unavailable')
    }
    if (adopt) {
      writeSecretFileAtomic(ownerFile, key)
    } else {
      keepSeparate()
    }
  }

  return { bootKey, scope, hermesHome, inspect, activate, deactivate, decide }
}

function hasProfiles(home: string): boolean {
  try {
    return readdirSync(path.join(home, 'profiles'), { withFileTypes: true }).some(entry => entry.isDirectory())
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return false
    }
    throw error
  }
}
