import { readFileSync } from 'node:fs'
import path from 'node:path'

import { writeSecretFileAtomic } from './hardening'
import type { SaaSAccountContext, SaaSSpaceIssue, SaaSSpaceSelection, SaaSSpaceSnapshot } from './saas-account-types'

const PERSONAL: SaaSSpaceSelection = { kind: 'personal' }

export function selectionFrom(value: unknown): SaaSSpaceSelection {
  if (value && typeof value === 'object' && 'kind' in value) {
    if (value.kind === 'personal') {
      return PERSONAL
    }
    if (
      value.kind === 'enterprise' &&
      'tenant_id' in value && typeof value.tenant_id === 'string' &&
      'membership_id' in value && typeof value.membership_id === 'string' &&
      'department_id' in value && typeof value.department_id === 'string'
    ) {
      return {
        kind: 'enterprise',
        tenant_id: value.tenant_id,
        membership_id: value.membership_id,
        department_id: value.department_id
      }
    }
  }
  throw new Error('Invalid workspace selection')
}

export function validateSaaSSpace(selection: SaaSSpaceSelection, context: SaaSAccountContext): SaaSSpaceIssue | null {
  if (selection.kind === 'personal') {
    return null
  }
  const membership = context.memberships.find(item =>
    item.tenant_id === selection.tenant_id && item.membership_id === selection.membership_id
  )
  if (!membership) {
    return 'membership-ended'
  }
  if (membership.status !== 'active') {
    return 'enterprise-suspended'
  }
  if (!membership.departments.some(department => department.id === selection.department_id)) {
    return 'department-changed'
  }

  return null
}

export function createSaaSSpaceStorage(scope: string) {
  const file = path.join(scope, 'saas-space.json')
  return {
    read(): SaaSSpaceSelection {
      let content: string
      try {
        content = readFileSync(file, 'utf8')
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
          return PERSONAL
        }
        throw error
      }
      try {
        return selectionFrom(JSON.parse(content))
      } catch {
        return PERSONAL
      }
    },
    write(selection: SaaSSpaceSelection) {
      writeSecretFileAtomic(file, JSON.stringify(selection))
    }
  }
}

export function createSaaSSpaceController(
  storage: ReturnType<typeof createSaaSSpaceStorage>,
  loadContext: () => Promise<SaaSAccountContext>,
  leave: (tenantId: string) => Promise<void>
) {
  let issue: SaaSSpaceIssue | null = null
  let tail = Promise.resolve()

  function queued<T>(action: () => Promise<T>): Promise<T> {
    const result = tail.then(action)
    tail = result.then(() => undefined, () => undefined)
    return result
  }

  function read(): Promise<SaaSSpaceSnapshot> {
    return queued(async () => {
      const context = await loadContext()
      const selection = storage.read()
      const nextIssue = validateSaaSSpace(selection, context)
      if (nextIssue) {
        storage.write(PERSONAL)
        issue = nextIssue
        return { context, selection: PERSONAL, issue }
      }
      return { context, selection, issue }
    })
  }

  function select(value: unknown): Promise<SaaSSpaceSnapshot> {
    return queued(async () => {
      const selection = selectionFrom(value)
      const context = await loadContext()
      const invalid = validateSaaSSpace(selection, context)
      if (invalid) {
        throw new Error(invalid)
      }
      storage.write(selection)
      issue = null
      return { context, selection, issue }
    })
  }

  function leaveEnterprise(): Promise<SaaSSpaceSnapshot> {
    return queued(async () => {
      const before = await loadContext()
      const membership = before.memberships[0]
      if (!membership) {
        throw new Error('membership-ended')
      }
      await leave(membership.tenant_id)
      storage.write(PERSONAL)
      issue = 'left-enterprise'
      const context = await loadContext()
      return { context, selection: PERSONAL, issue }
    })
  }

  return { read, select, leaveEnterprise }
}
