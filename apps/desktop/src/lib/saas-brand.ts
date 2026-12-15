import logo from '../../../../saas/api/saas_api/auth/zeroth.svg?no-inline'

export const zerothLogo = logo
export const zerothName = 'Zeroth AI'

export function productSaaSAccountEnabled(): boolean {
  return typeof window !== 'undefined' && window.hermesDesktop?.saasAccount?.enabled === true
}
