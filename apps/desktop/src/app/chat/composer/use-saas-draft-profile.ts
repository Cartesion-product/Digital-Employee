import { useStore } from '@nanostores/react'

import { useSessionView } from '@/app/chat/session-view'
import { $newChatProfile, $newChatRoute } from '@/store/profile'
import { $saasProfileScope, isSaaSEnterpriseProfile } from '@/store/saas-profile-scope'

import { useComposerScope } from './scope'

/** Name and model must follow Send's pinned owner while the previous Profile is still active. */
export function useSaaSDraftProfile() {
  const view = useSessionView()
  const scope = useComposerScope()
  const space = useStore($saasProfileScope)
  const runtime = useStore(view.$runtimeId)
  const stored = useStore(view.$storedId)
  const route = useStore($newChatRoute)
  const profile = useStore($newChatProfile)
  const draft = view.kind === 'primary' ? route?.targetProfile || route?.profile || profile : null
  const owner = scope.profile || draft

  return !runtime && !stored && owner && space && owner.startsWith(space) && isSaaSEnterpriseProfile(owner)
    ? owner
    : undefined
}
