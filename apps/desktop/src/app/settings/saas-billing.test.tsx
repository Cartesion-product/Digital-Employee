import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { createSaaSAccountStore } from '@/store/saas-account'

import type { SaaSBillingOverview, SaaSPurchaseInput, SaaSPurchases } from '../../../electron/saas-account-types'

import { SaaSBillingSettings } from './saas-billing'

const account = { id: 'user', email: 'employee@example.com', personal_workspace_id: 'personal' }
const context = {
  user_id: account.id,
  personal_workspace_id: account.personal_workspace_id,
  platform_permissions: [],
  memberships: [
    {
      membership_id: 'membership',
      tenant_id: 'tenant',
      tenant_name: '甲企业',
      status: 'active' as const,
      role: 'employee' as const,
      departments: [{ id: 'sales', name: '销售部' }],
      permissions: ['model.invoke'],
      billing_department_id: 'sales'
    }
  ]
}

function overview(balanceUnits = 1_002_500, tenantId: string | null = null): SaaSBillingOverview {
  return {
    userId: account.id,
    tenantId,
    balance: {
      account_id: 'account',
      space: tenantId ? 'enterprise' : 'personal',
      balance_units: balanceUnits,
      available_units: 750_000,
      reserved_units: 250_000,
      points_per_credit: 10_000
    },
    entries: { items: [], next_cursor: null },
    calls: {
      items: [
        {
          id: 'call-1',
          task_id: '12345678-1234-1234-1234-123456789012',
          model: 'deepseek-v4.1-flash',
          state: 'success',
          billing_state: 'settled',
          charged_units: 12_500,
          usage: { prompt_tokens: 10, completion_tokens: 4, total_tokens: 14 },
          started_at: '2026-12-17T08:00:00Z',
          duration_ms: 820,
          first_byte_ms: 210,
          error: null
        }
      ],
      next_cursor: null
    }
  }
}

async function setup(
  billing: () => Promise<SaaSBillingOverview>,
  purchase?: (input: SaaSPurchaseInput) => Promise<SaaSBillingOverview>
) {
  const native = {
    enabled: true,
    account: vi.fn(),
    session: vi.fn(),
    context: vi.fn(),
    space: vi.fn().mockResolvedValue({ context, selection: { kind: 'personal' }, issue: null }),
    selectSpace: vi.fn(),
    leaveEnterprise: vi.fn(),
    billing,
    purchase: vi.fn(purchase),
    openJoin: vi.fn(),
    openEnterprise: vi.fn(),
    signIn: vi.fn(),
    cancel: vi.fn(),
    openWorkspace: vi.fn(),
    signOut: vi.fn()
  }
  const controller = createSaaSAccountStore(native)
  controller.state.set({ phase: 'signed-in', account, notice: null, workspace: 'ready' })
  await controller.readSpace()
  return { controller, native }
}

afterEach(cleanup)

it('shows the active payer balance and groups the account holder’s calls by task', async () => {
  const billing = vi
    .fn<() => Promise<SaaSBillingOverview>>()
    .mockResolvedValueOnce(overview())
    .mockResolvedValueOnce(overview(230_000, 'tenant'))
  const { controller, native } = await setup(billing)
  expect(controller.spaceState.get().snapshot?.selection).toEqual({ kind: 'personal' })
  const { container } = render(<SaaSBillingSettings controller={controller} />)

  expect(await screen.findByText('100.25')).toBeTruthy()
  expect(screen.getByText('75')).toBeTruthy()
  expect(screen.getByText('25')).toBeTruthy()
  expect(screen.getByText('个人空间，仅展示当前账号发起的调用。')).toBeTruthy()
  expect(screen.getByText(/任务 12345678 · 1 次调用/)).toBeTruthy()
  fireEvent.click(container.querySelector('details summary')!)
  expect(await screen.findByText('deepseek-v4.1-flash')).toBeTruthy()
  expect(screen.getByText(/820 ms/)).toBeTruthy()
  expect(screen.getByText('1.25 积分')).toBeTruthy()
  expect(native.billing).toHaveBeenCalledTimes(1)

  await act(async () => {
    controller.spaceState.set({
      snapshot: {
        context,
        selection: { kind: 'enterprise', tenant_id: 'tenant', membership_id: 'membership', department_id: 'sales' },
        issue: null
      },
      busy: false,
      error: null
    })
  })
  await waitFor(() => expect(native.billing).toHaveBeenCalledTimes(2))
  expect(await screen.findByText('甲企业 · 企业共享池，仅展示当前账号发起的调用。')).toBeTruthy()
  expect(await screen.findByText('23')).toBeTruthy()
  expect(screen.queryByRole('region', { name: 'Membership & credits' })).toBeNull()
  expect(screen.queryByText('100.25')).toBeNull()
})

it('confirms the payer before a test purchase and resumes the same order through fulfillment', async () => {
  const product = {
    id: 'product',
    sku: 'credit-pack',
    version: 1,
    name: '入门积分包',
    description: '可用于企业空间。',
    kind: 'credit_pack' as const,
    audience: 'enterprise',
    currency: 'CNY',
    price_amount: '9.9000',
    credit_units: 1_000_000,
    gift_units: 100_000,
    duration_days: 90
  }
  const order = {
    id: '12345678-1234-1234-1234-123456789012',
    buyer_id: account.id,
    tenant_id: 'tenant',
    account_id: 'account',
    beneficiary: '甲企业',
    snapshot: product,
    payment_status: 'pending' as const,
    fulfillment_status: 'none' as const,
    created_at: '2026-12-18T00:00:00Z'
  }
  const current = (orders: SaaSPurchases['orders'], testPayment = true): SaaSBillingOverview => ({
    ...overview(1_002_500, 'tenant'),
    balance: { ...overview(1_002_500, 'tenant').balance, account_id: 'account' },
    purchases: {
      buyer_id: account.id,
      account_id: 'account',
      tenant_id: 'tenant',
      beneficiary: '甲企业',
      test_payment: testPayment,
      products: [product],
      orders,
      membership: null,
      lots: []
    }
  })
  const issued = {
    ...order,
    payment_status: 'paid' as const,
    fulfillment_status: 'issued' as const
  }
  const purchase = vi
    .fn<(input: SaaSPurchaseInput) => Promise<SaaSBillingOverview>>()
    .mockResolvedValueOnce(current([order]))
    .mockResolvedValueOnce(current([issued], false))
  const { controller } = await setup(async () => current([]), purchase)
  await act(async () => {
    controller.spaceState.set({
      snapshot: {
        context: {
          ...context,
          memberships: [{ ...context.memberships[0], role: 'admin', permissions: ['model.invoke', 'tenant.purchase'] }]
        },
        selection: { kind: 'enterprise', tenant_id: 'tenant', membership_id: 'membership', department_id: 'sales' },
        issue: null
      },
      busy: false,
      error: null
    })
  })
  render(<SaaSBillingSettings controller={controller} />)
  const region = await screen.findByRole('region', { name: '积分与模型用量' })
  await waitFor(() => expect(region.textContent).toContain('入门积分包'))
  fireEvent.click(screen.getByRole('button', { name: 'Select' }))
  expect(screen.getAllByText('Beneficiary · 甲企业')).toHaveLength(2)
  fireEvent.click(screen.getByRole('button', { name: 'Place order' }))
  await waitFor(() => expect(purchase).toHaveBeenCalledTimes(1))
  await waitFor(() => expect(screen.getByRole('button', { name: 'Simulate payment' })).toBeTruthy())
  fireEvent.click(screen.getByRole('button', { name: 'Simulate payment' }))
  await waitFor(() => expect(purchase).toHaveBeenCalledTimes(2))
  expect(purchase.mock.calls.map(([input]) => input.operation.action)).toEqual(['create', 'paid'])
  expect(purchase.mock.calls[1][0].operation).toMatchObject({ action: 'paid', orderId: order.id })
  await waitFor(() => expect(screen.getByText(/Paid · Credited/)).toBeTruthy())
})

it('withholds a different window’s payer and reloads the workspace before retry', async () => {
  const billing = vi
    .fn<() => Promise<SaaSBillingOverview>>()
    .mockResolvedValueOnce(overview(990_000, 'another-tenant'))
    .mockResolvedValueOnce(overview())
  const { controller, native } = await setup(billing)
  render(<SaaSBillingSettings controller={controller} />)

  const refresh = await screen.findByRole('button', { name: '刷新工作空间' })
  expect(screen.queryByText('99')).toBeNull()
  expect(screen.queryByText(/任务 12345678/)).toBeNull()
  fireEvent.click(refresh)
  expect(await screen.findByText('100.25')).toBeTruthy()
  expect(native.space).toHaveBeenCalledTimes(2)
})

it('discards a late result from the previous payer space', async () => {
  let resolvePersonal!: (value: SaaSBillingOverview) => void
  const personalResult = new Promise<SaaSBillingOverview>(resolve => {
    resolvePersonal = resolve
  })
  const billing = vi
    .fn<() => Promise<SaaSBillingOverview>>()
    .mockReturnValueOnce(personalResult)
    .mockResolvedValueOnce(overview(230_000, 'tenant'))
  const { controller } = await setup(billing)
  render(<SaaSBillingSettings controller={controller} />)
  await waitFor(() => expect(billing).toHaveBeenCalledTimes(1))

  await act(async () => {
    controller.spaceState.set({
      snapshot: {
        context,
        selection: { kind: 'enterprise', tenant_id: 'tenant', membership_id: 'membership', department_id: 'sales' },
        issue: null
      },
      busy: false,
      error: null
    })
  })
  expect(await screen.findByText('甲企业 · 企业共享池，仅展示当前账号发起的调用。')).toBeTruthy()
  expect(await screen.findByText('23')).toBeTruthy()

  await act(async () => {
    resolvePersonal(overview(990_000))
  })
  expect(screen.getByText('23')).toBeTruthy()
  expect(screen.queryByText('99')).toBeNull()
})

it('offers retry after a read failure and explains empty calls and ledger', async () => {
  const billing = vi
    .fn<() => Promise<SaaSBillingOverview>>()
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce({
      ...overview(),
      calls: { items: [], next_cursor: null }
    })
  const { controller } = await setup(billing)
  render(<SaaSBillingSettings controller={controller} />)

  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('余额暂时无法读取')
  fireEvent.click(screen.getByRole('button', { name: '重试' }))
  expect(await screen.findByText('当前空间还没有模型调用记录。')).toBeTruthy()
  expect(screen.getByText('暂无积分流水。')).toBeTruthy()
  expect(billing).toHaveBeenCalledTimes(2)
})

it('distinguishes an interrupted call from its pending charge and keeps missing usage unknown', async () => {
  const bill = overview()
  Object.assign(bill.calls.items[0], {
    state: 'interrupted',
    billing_state: 'unknown',
    charged_units: null,
    usage: {},
    error: '上游连接中断'
  })
  const { controller } = await setup(async () => bill)
  const { container } = render(<SaaSBillingSettings controller={controller} />)

  await screen.findByText(/任务 12345678/)
  const summary = container.querySelector('summary')!
  expect(summary.textContent).toContain('用量待确认')
  expect(summary.textContent).not.toContain('0 积分')
  fireEvent.click(summary)
  expect(screen.getByText(/已中断 · 待核对/)).toBeTruthy()
  expect(screen.getByText('上游连接中断')).toBeTruthy()
  expect(screen.getByText(/首字节 210 ms/)).toBeTruthy()
})

it('keeps a budget refusal visible with the action to take and no invented token total', async () => {
  const bill = overview()
  Object.assign(bill.calls.items[0], {
    state: 'failed',
    billing_state: 'denied',
    charged_units: null,
    usage: {},
    error: '部门本月可用额度不足，请联系企业管理员调整限额。'
  })
  const { controller } = await setup(async () => bill)
  const { container } = render(<SaaSBillingSettings controller={controller} />)
  await screen.findByText(/任务 12345678/)
  expect(container.querySelector('summary')?.textContent).toContain('预算拒绝')
  expect(container.querySelector('summary')?.textContent).not.toContain('0 Token')
  fireEvent.click(container.querySelector('summary')!)
  expect(screen.getByText(/请联系企业管理员调整限额/)).toBeTruthy()
})
