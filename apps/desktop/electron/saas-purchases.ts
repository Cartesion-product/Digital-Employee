import type { SaaSOrder, SaaSPurchaseInput, SaaSPurchases, SaaSSpaceSnapshot } from './saas-account-types'

type Send = <T>(path: string, init: RequestInit) => Promise<T>
const uuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i

function identifier(value: unknown) {
  if (typeof value !== 'string' || !uuid.test(value)) {
    throw new Error('Invalid purchase reference')
  }
  return value
}

export function canPurchase(snapshot: SaaSSpaceSnapshot) {
  const { selection, context } = snapshot
  return (
    !snapshot.issue &&
    (selection.kind === 'personal' ||
      context.memberships.some(
        member =>
          member.tenant_id === selection.tenant_id &&
          member.membership_id === selection.membership_id &&
          member.status === 'active' &&
          member.permissions.includes('tenant.purchase')
      ))
  )
}

export async function purchaseOrder(
  send: Send,
  headers: Record<string, string>,
  snapshot: SaaSSpaceSnapshot,
  input: unknown
) {
  const { context, selection } = snapshot
  const tenant = selection.kind === 'enterprise' ? selection.tenant_id : null
  const scope = input as SaaSPurchaseInput | undefined
  if (!canPurchase(snapshot) || scope?.userId !== context.user_id || scope.tenantId !== tenant || !scope.operation) {
    throw new Error('saas_account_unavailable')
  }
  const op = scope.operation
  if (op.action === 'refresh') {
    return identifier(op.orderId)
  }
  let order: SaaSOrder
  if (op.action === 'create') {
    order = await send<SaaSOrder>('/api/v1/orders', {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        tenant_id: tenant,
        product_id: identifier(op.productId),
        request_key: identifier(op.requestKey)
      })
    })
  } else {
    if (op.action !== 'paid' && op.action !== 'cancelled') {
      throw new Error('Invalid purchase action')
    }
    const query = new URLSearchParams({ result: op.action })
    if (tenant) {
      query.set('tenant_id', tenant)
    }
    order = await send<SaaSOrder>('/api/v1/orders/' + identifier(op.orderId) + '/test-payment?' + query.toString(), {
      method: 'POST',
      headers
    })
    if (order.id !== op.orderId) {
      throw new Error('Invalid purchase response')
    }
  }
  if (order.buyer_id !== context.user_id || order.tenant_id !== tenant) {
    throw new Error('Invalid purchase response')
  }
  return identifier(order.id)
}

export async function readPurchases(
  send: Send,
  headers: Record<string, string>,
  snapshot: SaaSSpaceSnapshot,
  orderId?: string
) {
  if (!canPurchase(snapshot)) {
    return undefined
  }
  const query = new URLSearchParams()
  if (snapshot.selection.kind === 'enterprise') {
    query.set('tenant_id', snapshot.selection.tenant_id)
  }
  if (orderId) {
    query.set('order_id', orderId)
  }
  // An older server can still supply balances and usage.
  return send<SaaSPurchases>('/api/v1/purchases?' + query.toString(), { headers }).catch(error => {
    if (orderId) {
      throw error
    }
    return null
  })
}
