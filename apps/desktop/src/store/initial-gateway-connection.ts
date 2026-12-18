import { atom } from 'nanostores'

import { $desktopBoot } from '@/store/boot'
import { $gatewayState } from '@/store/session'

// Persist the first successful connection across view remounts. A later socket
// drop should leave the workspace available for recovery instead of restoring
// the full-screen initial boot scene.
export const $initialGatewayConnectionEstablished = atom(false)

$gatewayState.subscribe(state => {
  if (state === 'open') {
    $initialGatewayConnectionEstablished.set(true)
  }
})

$desktopBoot.subscribe(boot => {
  if (!boot.running && boot.progress >= 100 && !boot.error) {
    $initialGatewayConnectionEstablished.set(true)
  }
})
