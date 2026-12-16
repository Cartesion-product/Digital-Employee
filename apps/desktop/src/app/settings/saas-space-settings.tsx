import { useStore } from '@nanostores/react'
import { useState } from 'react'

import { Button } from '@/components/ui/button'
import type { saasAccountController } from '@/store/saas-account'

import type { SaaSMembership, SaaSSpaceSelection } from '../../../electron/saas-account-types'

import { EnterpriseCatalog } from './saas-catalog'

type Controller = NonNullable<ReturnType<typeof saasAccountController>>

const issues = {
  'membership-ended': '企业成员资格已失效，已切回个人空间。',
  'enterprise-suspended': '企业已停用，已切回个人空间。',
  'department-changed': '原计费部门已不可用，已切回个人空间。',
  'left-enterprise': '已退出企业，当前为个人空间。'
}

const errors = {
  offline: '暂时无法读取企业空间，请稍后重试。',
  'last-admin': '请先在企业管理中交接管理员，再退出企业。',
  'operation-failed': '工作空间操作未完成，请刷新后重试。'
}

function EnterpriseSpace({
  busy, controller, membership, selection
}: {
  busy: boolean
  controller: Controller
  membership: SaaSMembership
  selection: SaaSSpaceSelection
}) {
  const [choice, setChoice] = useState('')
  const [leaving, setLeaving] = useState(false)
  const [openFailed, setOpenFailed] = useState(false)
  const selected = selection.kind === 'enterprise' && selection.membership_id === membership.membership_id
  const preferred = choice || (selected ? selection.department_id : membership.billing_department_id) || ''
  const department = membership.departments.some(item => item.id === preferred) ? preferred : ''
  const available = membership.status === 'active'

  return (
    <div className="space-y-2 rounded-md border p-3">
      <p className="text-sm">
        {membership.tenant_name} · {membership.role === 'admin' ? '企业管理员' : '员工'}
        {!available && ' · 已停用'}
      </p>
      {membership.departments.length > 0 ? (
        <label className="flex flex-wrap items-center gap-2 text-sm">
          计费部门
          <select
            className="rounded-md border bg-background px-2 py-1"
            disabled={busy || !available}
            onChange={event => setChoice(event.target.value)}
            value={department}
          >
            <option value="">选择部门</option>
            {membership.departments.map(item => (
              <option key={item.id} value={item.id}>{item.name}</option>
            ))}
          </select>
        </label>
      ) : (
        <p className="text-sm text-muted-foreground">企业管理员分配部门后可选择企业空间。</p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          disabled={busy || !available || !department}
          onClick={() => void controller.selectSpace({
            kind: 'enterprise',
            tenant_id: membership.tenant_id,
            membership_id: membership.membership_id,
            department_id: department
          })}
          variant="outline"
        >
          选择企业空间
        </Button>
        {membership.permissions.includes('tenant.departments.manage') && (
          <Button
            onClick={() => {
              setOpenFailed(false)
              void controller.openEnterprise().catch(() => setOpenFailed(true))
            }}
            variant="outline"
          >
            企业管理
          </Button>
        )}
        {leaving ? (
          <>
            <Button
              disabled={busy}
              onClick={() => void controller.leaveEnterprise().finally(() => setLeaving(false))}
              variant="destructive"
            >
              确认退出企业
            </Button>
            <Button onClick={() => setLeaving(false)} variant="ghost">取消</Button>
          </>
        ) : (
          <Button disabled={busy} onClick={() => setLeaving(true)} variant="ghost">退出企业</Button>
        )}
      </div>
      {openFailed && <p className="text-sm text-muted-foreground" role="status">无法打开企业管理，请重试。</p>}
    </div>
  )
}

export function SaaSSpaceSettings({ controller, onClose }: { controller: Controller; onClose?: () => void }) {
  const { busy, error, snapshot } = useStore(controller.spaceState)
  const [joinError, setJoinError] = useState(false)
  const selection = snapshot?.selection ?? { kind: 'personal' }
  const current = selection.kind === 'enterprise'
    ? snapshot?.context.memberships.find(membership => membership.membership_id === selection.membership_id)
    : undefined
  return (
    <section aria-label="工作空间" className="mt-4 space-y-3">
      <h3 className="text-sm font-semibold">工作空间</h3>
      <p aria-live="polite" className="text-sm">已选择：{current?.tenant_name ?? '个人空间'}</p>
      <p className="text-xs text-muted-foreground">切换空间只影响新会话。已打开的会话仍使用原空间的模型权限和计费账户。</p>
      {snapshot?.issue && <p className="text-sm text-muted-foreground" role="status">{issues[snapshot.issue]}</p>}
      {error && <p className="text-sm text-muted-foreground" role="status">{errors[error]}</p>}
      <div className="flex flex-wrap gap-2">
        <Button
          disabled={busy || selection.kind === 'personal'}
          onClick={() => void controller.selectSpace({ kind: 'personal' })}
          variant="outline"
        >
          选择个人空间
        </Button>
        <Button
          onClick={() => {
            setJoinError(false)
            void controller.openJoin().catch(() => setJoinError(true))
          }}
          variant="outline"
        >
          接受企业邀请
        </Button>
        {error === 'offline' && (
          <Button onClick={() => void controller.readSpace()} variant="ghost">刷新工作空间</Button>
        )}
      </div>
      {joinError && <p className="text-sm text-muted-foreground" role="status">无法打开邀请页，请重试。</p>}
      {snapshot?.context.memberships.map(membership => (
        <EnterpriseSpace
          busy={busy}
          controller={controller}
          key={membership.membership_id}
          membership={membership}
          selection={selection}
        />
      ))}
      {current && !busy && !error && current.permissions.includes('catalog.read') && selection.kind === 'enterprise' && (
        <EnterpriseCatalog
          catalog={controller.catalog}
          department={current.departments.find(d => d.id === selection.department_id)?.name}
          key={[snapshot?.context.user_id, selection.membership_id, selection.department_id].join('/')}
          onClose={onClose}
        />
      )}
    </section>
  )
}
