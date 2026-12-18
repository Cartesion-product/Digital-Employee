import { randomUuid } from '@hermes/shared'
import { useCallback, useEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { useI18n } from '@/i18n/context'
import { purchaseCopy } from '@/i18n/saas-purchases'
import type { saasAccountController } from '@/store/saas-account'

import type {
  SaaSBillingOverview,
  SaaSOrder,
  SaaSProduct,
  SaaSPurchaseAction,
  SaaSPurchases
} from '../../../electron/saas-account-types'

type Copy = ReturnType<typeof purchaseCopy>
type Controller = NonNullable<ReturnType<typeof saasAccountController>>

interface Props {
  controller: Controller
  data: SaaSBillingOverview
  update: (next: SaaSBillingOverview) => void
}

function orderState(order: SaaSOrder, t: Copy) {
  if (order.payment_status !== 'paid') {
    return order.payment_status === 'pending' ? t.pending : t.closed
  }
  const delivery = { none: t.issuing, pending: t.issuing, issued: t.issued, review: t.review }
  return [t.paid, delivery[order.fulfillment_status]].join(' · ')
}

function price(product: SaaSProduct, locale: string) {
  return new Intl.NumberFormat(locale, {
    style: 'currency',
    currency: product.currency,
    maximumFractionDigits: 4
  }).format(Number(product.price_amount))
}

function useCheckout({ controller, data, update }: Props) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const lock = useRef(false)
  const attempts = useRef(0)
  const { userId, tenantId } = data
  const submit = useCallback(
    async (operation: SaaSPurchaseAction, automatic = false) => {
      if (lock.current) {
        return false
      }
      attempts.current = automatic ? attempts.current + 1 : 0
      lock.current = true
      setBusy(true)
      setError(false)
      try {
        const response = await controller.purchase({ userId, tenantId, operation })
        if (
          response.userId !== userId ||
          response.tenantId !== tenantId ||
          response.balance.account_id !== data.balance.account_id ||
          !response.purchases
        ) {
          throw new Error('Invalid purchase response')
        }
        update(response)
        return true
      } catch {
        setError(true)
        return false
      } finally {
        lock.current = false
        setBusy(false)
      }
    },
    [controller, data, update, userId, tenantId]
  )

  const waiting = data.purchases?.orders.find(
    order => order.payment_status === 'paid' && order.fulfillment_status === 'pending'
  )
  useEffect(() => {
    if (!waiting || busy || error || attempts.current >= 12) {
      return
    }
    const timer = window.setTimeout(() => void submit({ action: 'refresh', orderId: waiting.id }, true), 5000)
    return () => window.clearTimeout(timer)
  }, [waiting, busy, error, submit])
  return { busy, error, submit }
}

type Checkout = ReturnType<typeof useCheckout>
interface SectionProps {
  store: SaaSPurchases
  checkout: Checkout
  t: Copy
  locale: string
  format: (units: number) => string
}

function Offers({ store, checkout, t, locale, format }: SectionProps) {
  const [intent, setIntent] = useState<Extract<SaaSPurchaseAction, { action: 'create' }> | null>(null)
  const products = intent ? store.products.filter(item => item.id === intent.productId) : store.products
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">{store.test_payment ? t.test : t.disabled}</p>
      {!products.length && <p className="text-sm text-muted-foreground">{t.empty}</p>}
      {products.map(item => (
        <article className="flex flex-wrap items-center justify-between gap-3" key={item.id}>
          <div className="min-w-0 space-y-1">
            <h5 className="text-sm font-medium">{item.name}</h5>
            <p className="text-xs text-muted-foreground">
              {item.kind === 'monthly_membership' ? t.month : t.pack + ' · ' + format(item.credit_units)}
              {item.gift_units > 0 && ' · ' + t.gift + ' ' + format(item.gift_units)}
              {' · '}
              {item.duration_days} {t.days}
            </p>
            {item.description && <p className="text-xs text-muted-foreground">{item.description}</p>}
            {intent && (
              <p className="text-xs font-medium">
                {t.beneficiary} · {store.beneficiary}
              </p>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <strong className="text-sm tabular-nums">{price(item, locale)}</strong>
            {intent ? (
              <>
                <Button disabled={checkout.busy} onClick={() => setIntent(null)} size="sm" variant="outline">
                  {t.back}
                </Button>
                <Button
                  disabled={checkout.busy || !store.test_payment}
                  onClick={async () => {
                    if (await checkout.submit(intent)) {
                      setIntent(null)
                    }
                  }}
                  size="sm"
                >
                  {t.create}
                </Button>
              </>
            ) : (
              <Button
                disabled={checkout.busy || !store.test_payment}
                onClick={() => setIntent({ action: 'create', productId: item.id, requestKey: randomUuid() })}
                size="sm"
                variant="outline"
              >
                {t.choose}
              </Button>
            )}
          </div>
        </article>
      ))}
    </div>
  )
}

function Orders({ store, checkout, t, locale }: SectionProps) {
  const [expanded, setExpanded] = useState(false)
  if (!store.orders.length) {
    return null
  }
  const list = expanded ? store.orders : store.orders.slice(0, 4)
  return (
    <div className="space-y-3">
      <h4 className="text-sm font-semibold">{t.history}</h4>
      {list.map(order => (
        <article className="flex flex-wrap items-center justify-between gap-2" key={order.id}>
          <div className="min-w-0 space-y-1">
            <p className="text-sm font-medium">
              {order.snapshot.name} · {price(order.snapshot, locale)}
            </p>
            <p className="text-xs">
              {orderState(order, t)} · {order.beneficiary}
            </p>
            <p className="select-text break-all text-xs text-muted-foreground">
              {new Date(order.created_at).toLocaleString(locale)} · {order.id}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={checkout.busy}
              onClick={() => void checkout.submit({ action: 'refresh', orderId: order.id })}
              size="sm"
              variant="outline"
            >
              {t.refresh}
            </Button>
            {order.payment_status === 'pending' && store.test_payment && (
              <>
                <Button
                  disabled={checkout.busy}
                  onClick={() => void checkout.submit({ action: 'cancelled', orderId: order.id })}
                  size="sm"
                  variant="outline"
                >
                  {t.cancel}
                </Button>
                <Button
                  disabled={checkout.busy}
                  onClick={() => void checkout.submit({ action: 'paid', orderId: order.id })}
                  size="sm"
                >
                  {t.pay}
                </Button>
              </>
            )}
          </div>
        </article>
      ))}
      {store.orders.length > 4 && (
        <Button onClick={() => setExpanded(!expanded)} size="inline" variant="textStrong">
          {expanded ? t.less : t.more}
        </Button>
      )}
    </div>
  )
}

function Lots({ store, t, locale, format }: SectionProps) {
  const [expanded, setExpanded] = useState(false)
  if (!store.lots.length) {
    return null
  }
  const list = expanded ? store.lots : store.lots.slice(0, 3)
  const sources = new Map([
    ['purchase_package', t.pack],
    ['purchase_gift', t.gift],
    ['membership_gift', t.month]
  ])
  return (
    <div className="space-y-2">
      <h4 className="text-sm font-semibold">{t.lots}</h4>
      {list.map(lot => (
        <div className="flex flex-wrap justify-between gap-2 text-xs" key={lot.id}>
          <span>
            {sources.get(lot.source_type) ?? t.points} · {t.remaining} {format(lot.remaining_units)} /{' '}
            {format(lot.original_units)}
          </span>
          {lot.expires_at && (
            <span className="text-muted-foreground">
              {lot.expired ? t.expired : t.valid} {new Date(lot.expires_at).toLocaleString(locale)}
            </span>
          )}
        </div>
      ))}
      {store.lots.length > 3 && (
        <Button onClick={() => setExpanded(!expanded)} size="inline" variant="textStrong">
          {expanded ? t.less : t.more}
        </Button>
      )}
    </div>
  )
}

export function SaaSPurchasePanel(props: Props) {
  const { locale } = useI18n()
  const t = purchaseCopy(locale)
  const checkout = useCheckout(props)
  const store = props.data.purchases
  if (store === undefined) {
    return null
  }
  if (!store) {
    return (
      <p className="text-sm text-muted-foreground" role="alert">
        {t.error}
      </p>
    )
  }
  const format = (value: number) =>
    (value / props.data.balance.points_per_credit).toLocaleString(locale, { maximumFractionDigits: 4 }) + ' ' + t.points
  const fields = { store, checkout, t, locale, format }
  const plan = store.membership
  return (
    <section aria-label={t.title} className="space-y-5 border-b py-4">
      <header className="space-y-1">
        <h3 className="text-sm font-semibold">{t.title}</h3>
        <p className="text-xs text-muted-foreground">
          {t.beneficiary} · {store.beneficiary}
        </p>
        {plan && (
          <p className="text-sm">
            {plan.product_sku} · {t[plan.status]} · {t.valid} {new Date(plan.current_period_end).toLocaleString(locale)}
            {plan.gift_status &&
              ' · ' +
                t.gift +
                ' ' +
                format(plan.gift_units ?? 0) +
                ' ' +
                (plan.gift_status === 'issued' ? t.issued : t.issuing)}
          </p>
        )}
      </header>
      <Offers {...fields} />
      {checkout.busy && (
        <p className="text-xs text-muted-foreground" role="status">
          {t.loading}
        </p>
      )}
      {checkout.error && (
        <p className="text-sm text-destructive" role="alert">
          {t.error}
        </p>
      )}
      <Orders {...fields} />
      <Lots {...fields} />
    </section>
  )
}
