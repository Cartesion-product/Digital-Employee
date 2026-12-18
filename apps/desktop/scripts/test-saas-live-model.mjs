import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { json } from 'node:stream/consumers'

import { _electron, expect } from '@playwright/test'

const fixture = await json(process.stdin)
const electron = process.env.SAAS_TEST_ELECTRON
const root = path.dirname(fixture.data)
assert.ok(electron && path.isAbsolute(electron))
assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/)

const seed = path.join(root, 'seed.cjs')
writeFileSync(
  seed,
  [
    'const {app, safeStorage} = require("electron")',
    'const {data, origin, tokens, account} = JSON.parse(process.env.TEST_ACCOUNT)',
    'app.setPath("userData", data)',
    'app.whenReady().then(() => {',
    '  if (!safeStorage.isEncryptionAvailable() || safeStorage.getSelectedStorageBackend?.() === "basic_text") throw Error("Secure storage unavailable")',
    '  const value = safeStorage.encryptString(JSON.stringify({origin, tokens, account}))',
    '  require("node:fs").writeFileSync(require("node:path").join(data, "saas-account.enc"), value)',
    '  app.quit()',
    '}).catch(() => app.exit(1))'
  ].join('\n'),
  { flag: 'wx' }
)
const seeded = spawnSync(electron, [seed], {
  env: { ...process.env, TEST_ACCOUNT: JSON.stringify(fixture) },
  timeout: 30_000,
  windowsHide: true
})
rmSync(seed)
assert.equal(seeded.status, 0, 'Could not initialize the temporary account in Electron safeStorage')

const app = await _electron.launch({
  executablePath: electron,
  args: ['.', '--disable-gpu'],
  env: {
    ...process.env,
    HERMES_HOME: path.join(root, 'hermes-home'),
    HERMES_DESKTOP_USER_DATA_DIR: fixture.data,
    HERMES_DESKTOP_IGNORE_EXISTING: '1',
    HERMES_DESKTOP_ISOLATED_BACKEND: '1',
    HERMES_DESKTOP_HERMES_ROOT: path.resolve('../..'),
    HERMES_DESKTOP_APP_NAME: 'ZerothLiveModelTest-' + Date.now(),
    HERMES_DESKTOP_SKIP_QUIT_CONFIRM: '1',
    HERMES_DESKTOP_SKIP_PROTOCOL_REGISTRATION: '1',
    HERMES_DESKTOP_CDP_PORT: 'off',
    HERMES_DESKTOP_DEV_SERVER: 'http://127.0.0.1:5174',
    HERMES_SAAS_ORIGIN: fixture.origin,
    HERMES_SAAS_MODELS: '1'
  }
})

try {
  const page = await app.firstWindow()
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => {
    if (message.type() === 'error') errors.push(`console: ${message.text()}`)
  })
  const bootScene = page.locator('.zeroth-boot-scene')
  // A cold Electron renderer can mount the shell before the gateway overlay.
  // Wait for that first mount so `toBeHidden` cannot pass on an absent node.
  await expect(bootScene).toHaveCount(1, { timeout: 120_000 })
  await expect(bootScene).toBeHidden({ timeout: 120_000 })
  const newChat = page.locator('[data-slot="new-session-split"] .portal-new-session-main')
  try {
    await expect(bootScene).toBeHidden({ timeout: 120_000 })
    // The branded overlay fades out before it is unmounted. Keep the second
    // check after that transition so a reconnect or first-run decision cannot
    // briefly reclaim pointer events between the two assertions.
    await page.waitForTimeout(1_000)
    await expect(newChat).toBeVisible({ timeout: 120_000 })
    await newChat.click()
  } catch (error) {
    const state = await page.evaluate(() => {
      const scene = document.querySelector('.zeroth-boot-scene')
      return {
        scene: scene && {
          className: scene.className,
          text: scene.innerText,
          opacity: getComputedStyle(scene).opacity,
          pointerEvents: getComputedStyle(scene).pointerEvents
        },
        body: document.body?.innerText?.slice(0, 1000) ?? '',
        rootHtml: document.querySelector('#root')?.innerHTML?.slice(0, 2000) ?? '',
        accountBridgeEnabled: window.hermesDesktop?.saasAccount?.enabled ?? false
      }
    })
    const bridgeSession = await page.evaluate(async () => {
      const bridge = window.hermesDesktop?.saasAccount
      if (!bridge?.enabled) return { enabled: false }
      return await Promise.race([
        bridge.session().then(value => ({
          resolved: true,
          account: Boolean(value.account),
          needsAuthorization: value.needsAuthorization,
          offline: value.offline,
          workspace: value.workspace
        })).catch(error => ({ resolved: true, error: String(error) })),
        new Promise(resolve => setTimeout(() => resolve({ timedOut: true }), 15_000))
      ])
    }).catch(error => ({ evaluationError: String(error) }))
    state.body = state.body?.replace(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi, '[email]')
    process.stderr.write(`M23 live Desktop state: ${JSON.stringify({ ...state, bridgeSession, errors })}\n`)
    throw error
  }

  const composer = page.locator('[data-slot="composer-root"] [contenteditable="true"]').first()
  await composer.fill('Reply with exactly the two uppercase letters OK, with no punctuation or other text.')
  await composer.press('Enter')
  await expect(page.getByText(/^OK[.!]?$/).last()).toBeVisible({ timeout: 90_000 })
  await page.waitForTimeout(1_000)
  assert.deepEqual(errors, [])
  process.stdout.write(JSON.stringify({ answer_visible: true }))
} finally {
  await app.close()
}
