export interface SaaSAccount {
  id: string
  email: string
  personal_workspace_id: string
}

export interface SaaSSession {
  account: SaaSAccount | null
  needsAuthorization: boolean
}

export interface SaaSAccountBridge {
  enabled: boolean
  account: () => Promise<SaaSAccount | null>
  session: () => Promise<SaaSSession>
  signIn: () => Promise<SaaSAccount>
  cancel: () => Promise<void>
  signOut: (localOnly?: boolean) => Promise<{ revoked: boolean }>
}
