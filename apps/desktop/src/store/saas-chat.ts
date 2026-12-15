import { LOCAL_CONNECTION_ID } from '@hermes/shared'

import { capabilityScoped, hermesApi } from '@/api/client'
import { createProfile } from '@/api/profiles'
import type { AgentProfileRoute } from '@/store/profile'
import { saasAccountController } from '@/store/saas-account'
import type { ProfilesResponse } from '@/types/hermes'

import { isSaaSEnterpriseProfile } from './saas-profile-scope'

const provisioning = new Map<string, Promise<void>>()

function ensureEnterpriseProfile(profile: string): Promise<void> {
  const existing = provisioning.get(profile)
  if (existing) {
    return existing
  }
  const scope = { connectionId: LOCAL_CONNECTION_ID }
  async function exists() {
    const { profiles } = await hermesApi<ProfilesResponse>({
      ...capabilityScoped(scope),
      path: '/api/profiles'
    })
    return profiles.some(item => item.name === profile)
  }

  const provision = async () => {
    if (await exists()) {
      return
    }
    try {
      await createProfile({
        name: profile,
        clone_from_default: false,
        mirror_credentials: false,
        share_auth: false,
        no_skills: true
      }, scope)
    } catch (error) {
      // The gateway can switch to multiplexed mode and close this HTTP
      // connection after committing the Profile.
      if (!(await exists().catch(() => false))) {
        throw error
      }
    }
  }
  const pending = provision().finally(() => provisioning.delete(profile))
  provisioning.set(profile, pending)
  return pending
}

export async function prepareSaaSChat(
  requestId: string,
  route: AgentProfileRoute | null,
  profile: string
) {
  const bridge = typeof window === 'undefined' ? undefined : window.hermesDesktop?.saasAccount
  const controller = saasAccountController()
  const startTask = bridge?.startTask
  const bindTask = bridge?.bindTask
  const current = controller?.state.get()
  if (!controller || !startTask || !bindTask || !current?.account || current.workspace !== 'ready') {
    return
  }

  const existing = controller.spaceState.get()
  if (!existing.snapshot && !existing.error && current.phase === 'signed-in') {
    await controller.readSpace()
  }
  const { snapshot } = controller.spaceState.get()
  if (controller.state.get().account?.id !== current.account.id) {
    throw new Error('The account changed while preparing the chat')
  }

  const activeProfile = route?.profile ?? profile
  const previousEnterprise = isSaaSEnterpriseProfile(activeProfile)
  const logicalProfile = previousEnterprise ? 'default' : activeProfile
  const selection = snapshot?.selection
  const enterprise = selection?.kind === 'enterprise'
  const personalRoute = previousEnterprise
    ? { connectionId: LOCAL_CONNECTION_ID, profile: 'default', mode: 'local' as const }
    : route

  if (!selection || current.phase !== 'signed-in') {
    return previousEnterprise ? { route: personalRoute, enterprise: false, bind: undefined } : undefined
  }

  let started
  try {
    started = await startTask({
      request_id: requestId,
      user_id: current.account.id,
      space: selection,
      profile: enterprise ? activeProfile : logicalProfile
    })
  } catch (error) {
    if (enterprise) {
      void controller.readSpace()
      throw error
    }
    // A local personal chat can start while the SaaS service is offline.
    if (String(error).includes('saas_account_unavailable')) {
      return { route: personalRoute, enterprise: false, bind: undefined }
    }
    throw error
  }
  let ownerRoute = personalRoute
  if (enterprise) {
    await ensureEnterpriseProfile(started.profile)
    ownerRoute = { connectionId: LOCAL_CONNECTION_ID, profile: started.profile, mode: 'local' }
  }
  return {
    route: ownerRoute,
    enterprise,
    bind: (sessionId: string) => bindTask({
      connectionId: ownerRoute?.connectionId ?? null,
      profile: ownerRoute?.profile ?? logicalProfile,
      sessionId,
      taskId: started.owner.task_id
    })
  }
}
