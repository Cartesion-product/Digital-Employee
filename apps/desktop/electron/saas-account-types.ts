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

export interface SaaSCatalogItem {
  id: string
  template_id: string
  revision: number
  version: number
  name: string
  changes: string
  bytes: number
  sha256: string
  model_preference: string | null
  created_at: string
}

export interface SaaSReleasePreview extends SaaSCatalogItem {
  manifest_sha256: string
  skills: string[]
  connectors: { name: string; tools: string[]; authorization: string }[]
  profile?: string
  installedModel?: string
  error?: string
}

export interface SaaSCatalogResponse {
  items: SaaSReleasePreview[]
  next_cursor: string | null
  models: string[]
  labels: Record<string, string>
  default: string
}

export interface SaaSInstallRequest {
  id: string
  manifest_sha256: string
  model?: string
}

export interface SaaSInstallResult {
  profile: string
  existing: boolean
  model?: string
}

export interface SaaSAccountBridge {
  enabled: boolean
  account: () => Promise<SaaSAccount | null>
  session: () => Promise<SaaSSession>
  context: () => Promise<SaaSAccountContext>
  space: () => Promise<SaaSSpaceSnapshot>
  selectSpace: (selection: SaaSSpaceSelection) => Promise<SaaSSpaceSnapshot>
  leaveEnterprise: () => Promise<SaaSSpaceSnapshot>
  catalog?: (cursor?: string) => Promise<SaaSCatalogResponse>
  installRelease?: (request: SaaSInstallRequest) => Promise<SaaSInstallResult>
  startTask?: (input: SaaSTaskStart) => Promise<SaaSStartedTask>
  bindTask?: (input: SaaSSessionTask) => Promise<void>
  openJoin: () => Promise<void>
  openEnterprise: () => Promise<void>
  signIn: () => Promise<SaaSAccount>
  cancel: () => Promise<void>
  openWorkspace: (decision?: 'adopt' | 'separate' | 'guest') => Promise<void>
  signOut: (localOnly?: boolean) => Promise<{ revoked: boolean }>
}
