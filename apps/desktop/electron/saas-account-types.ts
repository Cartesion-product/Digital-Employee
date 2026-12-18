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

export interface SaaSCreditBalance {
  account_id: string
  space: 'personal' | 'enterprise'
  balance_units: number
  available_units: number
  reserved_units: number
  points_per_credit: number
}

export interface SaaSCreditEntry {
  id: string
  entry_type: 'grant' | 'reversal' | 'spend'
  amount_units: number
  source_type: string
  source_key: string
  reverses_entry_id: string | null
  created_at: string
}

export interface SaaSModelCallUsage {
  id: string
  task_id: string
  model: string
  state: 'running' | 'success' | 'failed' | 'interrupted' | 'denied'
  billing_state: 'reserved' | 'unknown' | 'settled' | 'not_sent' | 'free' | 'test' | 'unbilled' | string
  charged_units: number | null
  usage: {
    prompt_tokens?: number
    completion_tokens?: number
    total_tokens?: number
    cached_tokens?: number
    reasoning_tokens?: number
  }
  started_at: string
  duration_ms: number | null
  first_byte_ms: number | null
  error: string | null
}

export interface SaaSBillingOverview {
  userId: string
  tenantId: string | null
  balance: SaaSCreditBalance
  entries: { items: SaaSCreditEntry[]; next_cursor: string | null }
  calls: { items: SaaSModelCallUsage[]; next_cursor: string | null }
  purchases?: SaaSPurchases | null
}

export interface SaaSProduct {
  id: string
  name: string
  description: string
  kind: 'credit_pack' | 'monthly_membership'
  currency: string
  price_amount: string
  credit_units: number
  gift_units: number
  duration_days: number
}

export interface SaaSOrder {
  id: string
  buyer_id: string
  tenant_id: string | null
  account_id: string
  beneficiary: string
  snapshot: SaaSProduct
  payment_status: 'pending' | 'paid' | 'cancelled'
  fulfillment_status: 'none' | 'pending' | 'issued' | 'review'
  created_at: string
}

export interface SaaSPurchases {
  buyer_id: string
  account_id: string
  tenant_id: string | null
  beneficiary: string
  test_payment: boolean
  products: SaaSProduct[]
  orders: SaaSOrder[]
  membership: {
    product_sku: string
    current_period_end: string
    status: 'active' | 'cancelled' | 'expired'
    gift_status: 'issued' | 'scheduled' | null
    gift_units: number | null
  } | null
  lots: {
    id: string
    source_type: string
    remaining_units: number
    original_units: number
    expires_at: string | null
    expired: boolean
  }[]
}

export type SaaSPurchaseAction =
  | { action: 'create'; productId: string; requestKey: string }
  | { action: 'paid' | 'cancelled' | 'refresh'; orderId: string }

export interface SaaSPurchaseInput {
  userId: string
  tenantId: string | null
  operation: SaaSPurchaseAction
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

export interface SaaSConnectorAction {
  action: 'authorize' | 'revoke'
  release: string
  connector: string
}

export interface SaaSReleasePreview extends SaaSCatalogItem {
  manifest_sha256: string
  skills: string[]
  connectors: {
    id: string
    name: string
    tools: string[]
    authorization: string
    state?: 'authorized' | 'required' | 'expired' | 'revoked' | 'unavailable' | 'unknown'
    expires_at?: string | null
  }[]
  profile?: string
  installedModel?: string
  installedVersion?: number
  updateAvailable?: boolean
  previousVersion?: number
  previousReleaseId?: string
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

export type SaaSUpdateResolution = 'local' | 'release'

export interface SaaSUpdateConflict {
  path: string
  base_sha256: string | null
  local_sha256: string | null
  release_sha256: string | null
}

export interface SaaSUpdateRequest {
  id: string
  manifest_sha256: string
  profile: string
  model?: string
  resolutions?: Record<string, SaaSUpdateResolution>
}

export type SaaSUpdateResult =
  | { status: 'conflict'; profile: string; conflicts: SaaSUpdateConflict[] }
  | { status: 'updated'; profile: string; version: number; model?: string }
  | { status: 'rolled_back'; profile: string; version: number; model?: string }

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
  updateRelease?: (request: SaaSUpdateRequest) => Promise<SaaSUpdateResult>
  rollbackRelease?: (request: { profile: string; release_id?: string }) => Promise<SaaSUpdateResult>
  connectorAction?: (input: SaaSConnectorAction) => Promise<void>
  startTask?: (input: SaaSTaskStart) => Promise<SaaSStartedTask>
  bindTask?: (input: SaaSSessionTask) => Promise<void>
  billing?: () => Promise<SaaSBillingOverview>
  purchase?: (input: SaaSPurchaseInput) => Promise<SaaSBillingOverview>
  openJoin: () => Promise<void>
  openEnterprise: () => Promise<void>
  signIn: () => Promise<SaaSAccount>
  cancel: () => Promise<void>
  openWorkspace: (decision?: 'adopt' | 'separate' | 'guest') => Promise<void>
  signOut: (localOnly?: boolean) => Promise<{ revoked: boolean }>
}
