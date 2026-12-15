import { useStore } from '@nanostores/react'
import { Link } from 'react-router'

import { SETTINGS_ROUTE } from '@/app/routes'
import { useI18n } from '@/i18n'
import { saasAccountController } from '@/store/saas-account'

const personal: Record<string, string> = {
  ar: 'مساحة العمل الشخصية',
  de: 'Persönlicher Bereich',
  en: 'Personal workspace',
  es: 'Espacio personal',
  fr: 'Espace personnel',
  ja: '個人ワークスペース',
  ru: 'Личное пространство',
  zh: '个人空间',
  'zh-hant': '個人空間'
}

export function SaaSSpaceIndicator() {
  const controller = saasAccountController()
  return controller ? <WorkspaceIndicator spaceState={controller.spaceState} /> : null
}

function WorkspaceIndicator({ spaceState }: {
  spaceState: NonNullable<ReturnType<typeof saasAccountController>>['spaceState']
}) {
  const { locale } = useI18n()
  const { snapshot } = useStore(spaceState)
  if (!snapshot) {
    return null
  }
  const { selection, context } = snapshot
  const company = selection.kind === 'enterprise'
    ? context.memberships.find(row => row.membership_id === selection.membership_id)
    : undefined
  const department = selection.kind === 'enterprise'
    ? company?.departments.find(row => row.id === selection.department_id)
    : undefined
  const label = company && department ? company.tenant_name + ' · ' + department.name : (personal[locale] ?? personal.en)
  return (
    <Link
      className="fixed right-4 bottom-9 z-10 max-w-48 truncate rounded-md border bg-background px-2 py-1 text-xs text-muted-foreground focus-visible:outline-2"
      data-saas-workspace={selection.kind}
      to={SETTINGS_ROUTE + '?tab=saas-account'}
    >
      {label}
    </Link>
  )
}
