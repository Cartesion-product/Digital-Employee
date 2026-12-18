// Called by saas/api/tests/test_desktop_billing.py with a throwaway local account on stdin.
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

// Use the same Electron safeStorage backend as the app. No plaintext token file or product login bypass.
const seed = path.join(root, 'seed.cjs')
writeFileSync(
  seed,
  [
    "const {app, safeStorage} = require('electron')",
    'const {data, origin, tokens, account} = JSON.parse(process.env.TEST_ACCOUNT)',
    "app.setPath('userData', data)",
    'app.whenReady().then(() => {',
    "  if (!safeStorage.isEncryptionAvailable() || safeStorage.getSelectedStorageBackend?.() === 'basic_text') throw Error('Secure storage unavailable')",
    '  const value = safeStorage.encryptString(JSON.stringify({origin, tokens, account}))',
    "  require('node:fs').writeFileSync(require('node:path').join(data, 'saas-account.enc'), value)",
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
    HERMES_HOME: path.join(root, 'legacy-home'),
    HERMES_DESKTOP_USER_DATA_DIR: fixture.data,
    HERMES_DESKTOP_IGNORE_EXISTING: '1',
    HERMES_DESKTOP_ISOLATED_BACKEND: '1',
    HERMES_DESKTOP_HERMES_ROOT: path.resolve('../..'),
    HERMES_DESKTOP_APP_NAME: 'ZerothBillingTest-' + Date.now(),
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
  const reportStartupFailure = async error => {
    const state = await page
      .evaluate(() => ({
        title: document.title,
        path: location.pathname,
        readyState: document.readyState,
        body: document.body?.innerText?.slice(0, 2400) ?? ''
      }))
      .catch(cause => ({ evaluationError: String(cause) }))
    state.body = state.body?.replace(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi, '[email]')
    state.pageErrors = errors
    const screenshot = path.join(root, 'desktop-startup-failure.png')
    await page.screenshot({ path: screenshot, fullPage: true }).catch(() => undefined)
    process.stderr.write(`Desktop startup state (${error.message}): ${JSON.stringify({ ...state, screenshot })}\n`)
  }
  const settings = page.getByRole('button', { name: /^(Settings|设置)$/ })
  const accountSettings = page.getByRole('button', { name: /数字员工账号/ })
  const billing = page.getByRole('region', { name: '积分与模型用量' })
  const openSettings = async () => {
    try {
      const bootScene = page.locator('.zeroth-boot-scene')
      await expect(bootScene).toBeHidden({ timeout: 120_000 })
      await page.waitForTimeout(1_000)
      await expect(bootScene).toBeHidden({ timeout: 120_000 })
      if (await billing.isVisible().catch(() => false)) {
        return
      }
      await settings.click({ timeout: 10_000 })
      await accountSettings.click({ timeout: 10_000 })
    } catch (error) {
      await reportStartupFailure(error)
      throw error
    }
  }
  const purchaseWithinCurrentSpace = async () => {
    await billing.getByRole('button', { name: /^(Select|选购)$/ }).click()
    await expect(billing).toContainText(/Beneficiary|受益账户/)
    await billing.getByRole('button', { name: /^(Place order|确认下单)$/ }).click()
    const pay = billing.getByRole('button', { name: /^(Simulate payment|模拟支付)$/ })
    await expect(pay).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: /^(对话|Chats)$/ }).click()
    await expect(page.locator('.zeroth-boot-scene')).toBeHidden({ timeout: 120_000 })
    await openSettings()
    await expect(billing).toContainText(/Awaiting payment|待支付/)
    await billing.getByRole('button', { name: /^(Simulate payment|模拟支付)$/ }).click()
    await expect(billing).toContainText(/Credited|已到账/, { timeout: 90_000 })
  }
  try {
    await expect(page.locator('.zeroth-boot-scene')).toBeHidden({ timeout: 120_000 })
    await expect(settings).toBeVisible({ timeout: 120_000 })
  } catch (error) {
    await reportStartupFailure(error)
    throw error
  }
  await openSettings()
  await expect(page.getByRole('region', { name: '数字员工账号' })).toContainText(fixture.account.email)
  const shown = {}
  for (const kind of ['enterprise', 'personal']) {
    const work = kind === 'enterprise'
    if (work) await page.getByLabel('计费部门').selectOption(fixture.department)
    await page.getByRole('button', { name: work ? '选择企业空间' : '选择个人空间', exact: true }).click()
    const label = work ? '甲企业 · 企业共享池' : '个人空间'
    await expect(billing).toContainText(label)
    await expect(billing).toContainText('当前空间还没有模型调用记录。', { timeout: 30_000 })
    await purchaseWithinCurrentSpace()
    await page.getByRole('button', { name: /^(对话|Chats)$/ }).click()
    if (!work) await page.locator('[data-slot="new-session-split"] .portal-new-session-main').click()

    const composer = page.locator('[data-slot="composer-root"] [contenteditable="true"]').first()
    await composer.fill('请读取测试文件 ' + path.join(root, kind + '.txt'))
    await composer.press('Enter')
    await expect(page.getByText('读取完成 ' + kind, { exact: true })).toBeVisible({ timeout: 160_000 })

    await openSettings()
    await expect(billing).toContainText(label)
    await expect(billing).toContainText(/Paid.*Credited|已支付.*已到账/)
    const task = billing.locator('details')
    await expect(task).toHaveCount(1, { timeout: 30_000 })
    const summary = task.locator('summary')
    await summary.click()
    const rows = task.getByText(/sales-daily · 已结算/)
    await expect(rows.nth(1)).toBeVisible()
    const count = await rows.count()
    await expect(task.getByText(/输入 130 \/ 输出 15 Token · .*总耗时/)).toHaveCount(count)
    await expect(billing.getByText('模型消费', { exact: true })).toHaveCount(count)
    await expect(summary).toContainText(count + ' 次调用')
    await expect(summary).toContainText(count * 145 + ' Token · ' + (count * 2) / 10_000 + ' 积分')
    const match = /任务 ([a-f0-9]{8})/.exec(await summary.innerText())
    assert.ok(match)
    shown[kind] = { task: match[1], count }
  }
  assert.deepEqual(errors, [])
  process.stdout.write(JSON.stringify(shown))
} finally {
  await app.close()
}
