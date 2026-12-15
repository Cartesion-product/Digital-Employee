export interface SaaSAccount {
  id: string
  email: string
  personal_workspace_id: string
}

export interface SaaSAccountBridge {
  account: () => Promise<SaaSAccount | null>
  signIn: () => Promise<SaaSAccount>
  cancel: () => Promise<void>
  signOut: () => Promise<void>
}
