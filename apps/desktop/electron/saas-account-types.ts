export interface SaaSAccount {
  id: string
  email: string
  personal_workspace_id: string
}

export type SaaSWorkspace = 'ready' | 'legacy-available' | 'restart-required'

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
  signIn: () => Promise<SaaSAccount>
  cancel: () => Promise<void>
  openWorkspace: (decision?: 'adopt' | 'separate' | 'guest') => Promise<void>
  signOut: (localOnly?: boolean) => Promise<{ revoked: boolean }>
}
