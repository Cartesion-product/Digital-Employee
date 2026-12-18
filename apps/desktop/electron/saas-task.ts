import { createHash } from 'node:crypto'

import type {
  SaaSSession,
  SaaSSpaceSelection,
  SaaSStartedTask,
  SaaSTaskOwner,
  SaaSTaskStart
} from './saas-account-types'
import { selectionFrom } from './saas-spaces'

export const taskIdPattern = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i

export function parseTaskStart(value: unknown): SaaSTaskStart {
  if (
    !value ||
    typeof value !== 'object' ||
    !('request_id' in value) ||
    !('user_id' in value) ||
    !('space' in value) ||
    !('profile' in value) ||
    typeof value.request_id !== 'string' ||
    !taskIdPattern.test(value.request_id) ||
    typeof value.user_id !== 'string' ||
    typeof value.profile !== 'string' ||
    value.profile.length > 128
  ) {
    throw new Error('Invalid workspace task')
  }
  return {
    request_id: value.request_id,
    user_id: value.user_id,
    space: selectionFrom(value.space),
    profile: value.profile
  }
}

export function canStartTask(snapshot: SaaSSession, userId: string, signingOut: boolean, restarting: boolean) {
  return (
    !signingOut && !restarting && !snapshot.offline && snapshot.workspace === 'ready' && snapshot.account?.id === userId
  )
}

export function taskOwnerMatches(
  owner: SaaSTaskOwner,
  userId: string,
  accountWorkspaceId: string,
  space: SaaSSpaceSelection,
  signingOut: boolean,
  restarting: boolean
) {
  const payerId = space.kind === 'personal' ? accountWorkspaceId : space.tenant_id
  return (
    !signingOut &&
    !restarting &&
    owner.user_id === userId &&
    JSON.stringify(selectionFrom(owner.space)) === JSON.stringify(space) &&
    owner.payer_id === payerId
  )
}

export function taskProfile(
  profile: string,
  owner: SaaSTaskOwner,
  space: SaaSSpaceSelection,
  enterprisePrefix: (userId: string, space: Extract<SaaSSpaceSelection, { kind: 'enterprise' }>) => string
): SaaSStartedTask {
  if (space.kind === 'personal') {
    return { owner, profile }
  }
  const prefix = enterprisePrefix(owner.user_id, space)
  const sameProfileScope = profile.startsWith(prefix) && /^[a-f0-9]{20}$/.test(profile.slice(prefix.length))
  const logicalProfile = profile.startsWith('saas-tenant-') ? 'default' : profile
  const scopedProfile = sameProfileScope
    ? profile
    : prefix + createHash('sha256').update(logicalProfile).digest('hex').slice(0, 20)
  return { owner, profile: scopedProfile }
}
