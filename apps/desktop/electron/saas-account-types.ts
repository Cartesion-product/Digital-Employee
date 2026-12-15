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

export interface SaaSSession {
  account: SaaSAccount | null
  needsAuthorization: boolean
  workspace?: SaaSWorkspace
  offline?: boolean
}

export interface SaaSAccountBridge {
  enabled: boolean
  account: () => Promise<SaaSAccount | null>
  session: () => Promise<SaaSSession>
  context: () => Promise<SaaSAccountContext>
  openJoin: () => Promise<void>
  openEnterprise: () => Promise<void>
  signIn: () => Promise<SaaSAccount>
  cancel: () => Promise<void>
  openWorkspace: (decision?: 'adopt' | 'separate' | 'guest') => Promise<void>
  signOut: (localOnly?: boolean) => Promise<{ revoked: boolean }>
}
