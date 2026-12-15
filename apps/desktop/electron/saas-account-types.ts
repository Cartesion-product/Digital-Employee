export interface SaaSAccount {
  id: string
  email: string
  personal_workspace_id: string
}

export type SaaSWorkspace = 'ready' | 'legacy-available' | 'restart-required'

export interface SaaSMembership {
  membership_id: string
  tenant_id: string
  tenant_name: string
  status: 'active' | 'suspended'
  role: 'admin' | 'employee'
  departments: { id: string; name: string }[]
  permissions: string[]
  billing_department_id: string | null
}

export interface SaaSAccountContext {
  user_id: string
  personal_workspace_id: string
  platform_permissions: string[]
  memberships: SaaSMembership[]
}

export type SaaSSpaceSelection =
  | { kind: 'personal' }
  | { kind: 'enterprise'; tenant_id: string; membership_id: string; department_id: string }

export type SaaSSpaceIssue = 'membership-ended' | 'enterprise-suspended' | 'department-changed' | 'left-enterprise'

export interface SaaSSpaceSnapshot {
  context: SaaSAccountContext
  selection: SaaSSpaceSelection
  issue: SaaSSpaceIssue | null
  profile_prefix?: string
}

export interface SaaSSession {
  account: SaaSAccount | null
  needsAuthorization: boolean
  workspace?: SaaSWorkspace
  offline?: boolean
}

export interface SaaSTaskOwner {
  task_id: string
  user_id: string
  space: SaaSSpaceSelection
  payer_id: string
}

export interface SaaSTaskStart {
  request_id: string
  user_id: string
  space: SaaSSpaceSelection
  profile: string
}

export interface SaaSStartedTask {
  owner: SaaSTaskOwner
  profile: string
}

export interface SaaSSessionTask {
  connectionId: string | null
  profile: string
  sessionId: string
  taskId: string
}

export interface SaaSAccountBridge {
  enabled: boolean
  account: () => Promise<SaaSAccount | null>
  session: () => Promise<SaaSSession>
  context: () => Promise<SaaSAccountContext>
  space: () => Promise<SaaSSpaceSnapshot>
  selectSpace: (selection: SaaSSpaceSelection) => Promise<SaaSSpaceSnapshot>
  leaveEnterprise: () => Promise<SaaSSpaceSnapshot>
  startTask?: (input: SaaSTaskStart) => Promise<SaaSStartedTask>
  bindTask?: (input: SaaSSessionTask) => Promise<void>
  openJoin: () => Promise<void>
  openEnterprise: () => Promise<void>
  signIn: () => Promise<SaaSAccount>
  cancel: () => Promise<void>
  openWorkspace: (decision?: 'adopt' | 'separate' | 'guest') => Promise<void>
  signOut: (localOnly?: boolean) => Promise<{ revoked: boolean }>
}
