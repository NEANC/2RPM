import { expect, test } from '@playwright/test'

import { buildState, installFakeBridge } from './fake-bridge'

const PAGES = [
  { key: 'home', title: '主页', control: '[data-action="save"]' },
  { key: 'monitor', title: '监视设置', control: '[data-field="monitor.mode"]' },
  { key: 'screenshot', title: '截图设置', control: '[data-action="capture_test"]' },
  { key: 'push', title: '推送设置', control: '[data-action="add_channel"]' },
  { key: 'external', title: '外部程序设置', control: '[data-field="external.on_end"]' },
  { key: 'logs', title: '日志设置', control: '[data-action="open_log_dir"]' },
  { key: 'settings', title: '设置', control: '[data-preference="theme"]' },
] as const

const ALLOWED_ORIGIN = 'http://127.0.0.1:5187'

// 外部请求判定：数据 URL 直接允许，其余必须逐字符比对 origin，
// 避免 http://127.0.0.1:51870/... 这类前缀伪装被字符串前缀放行。
function isAllowedRequest(url: string): boolean {
  if (url.startsWith('data:')) {
    return true
  }
  try {
    const parsed = new URL(url)
    // 带 userinfo 的来源伪装即使 origin 解析后与允许来源相同，
    // 也一律按外部请求拒绝：username 或 password 任一非空都拒绝，
    // 避免 http://127.0.0.1:5187@... 与 http://:pass@... 被放行。
    return parsed.username === '' && parsed.password === '' &&
      parsed.origin === ALLOWED_ORIGIN
  } catch {
    return false
  }
}

test('外壳包含七页、固定状态栏与深色主题', async ({ page }) => {
  await installFakeBridge(page)
  await page.goto('/')

  const nav = page.locator('button[data-page]')
  await expect(nav).toHaveCount(7)

  const keys = await nav.evaluateAll((buttons) => (
    buttons.map((button) => button.getAttribute('data-page'))
  ))
  expect(keys).toEqual([
    'home',
    'monitor',
    'screenshot',
    'push',
    'external',
    'logs',
    'settings',
  ])

  await expect(page.locator('.app')).toHaveAttribute('data-theme', 'dark')
  await expect(page.locator('footer.status-bar')).toHaveAttribute(
    'role', 'status')
  await expect(page.locator('footer.status-bar')).toBeVisible()
  await expect(page.locator('.status-state')).toHaveText('已保存')
})

// 检查实际绘制的背景，防止侧栏、输入框或弹窗混用另一套主题色。
for (const palette of [
  { theme: 'dark', base: 'rgb(31, 31, 31)', panel: 'rgb(43, 43, 43)',
    field: 'rgb(50, 50, 50)', selected: 'rgb(50, 50, 50)', mask: 'rgb(27, 27, 27)' },
  { theme: 'light', base: 'rgb(242, 245, 249)', panel: 'rgb(255, 255, 255)',
    field: 'rgb(245, 247, 250)', selected: 'rgb(229, 239, 255)', mask: 'rgb(230, 235, 242)' },
] as const) {
  test(`${palette.theme} 主题按层级显示页面、控件和弹窗背景`, async ({ page }) => {
    await installFakeBridge(page, buildState({ theme: palette.theme }))
    await page.goto('/')
    const summary = page.locator('.monitor-summary')
    await expect(summary).toHaveCSS('background-color', palette.field)
    await summary.hover()
    await expect(summary).not.toHaveCSS('background-color', palette.field)
    await page.locator('[data-page="push"]').click()
    await expect(page.locator('.app')).toHaveCSS('background-color', palette.base)
    for (const selector of ['.sidebar', '[data-card="channels"]', '.status-bar']) {
      await expect(page.locator(selector)).toHaveCSS('background-color', palette.panel)
    }
    await expect(page.locator('.nav-item.active')).toHaveCSS('background-color', palette.selected)
    await expect(page.locator('[data-field="push.retry.interval"]')).toHaveCSS('background-color', palette.field)
    await page.locator('[data-action="add_channel"]').click()
    const dialog = page.getByRole('dialog', { name: '添加通道' })
    await expect(dialog).toHaveCSS('background-color', palette.panel)
    expect(await dialog.evaluate(el => getComputedStyle(el, '::backdrop').backgroundColor)).toBe(palette.mask)
  })
}

test('七页逐项切换且外壳与状态栏常驻', async ({ page }) => {
  await installFakeBridge(page)
  await page.goto('/')

  for (const entry of PAGES) {
    await page.locator(`button[data-page="${entry.key}"]`).click()
    const root = page.locator(`[data-page-root="${entry.key}"]`)
    await expect(root).toBeVisible()
    await expect(root.locator('h1')).toHaveText(entry.title)
    await expect(root.locator(entry.control).first()).toBeVisible()
    await expect(page.locator('aside.sidebar')).toBeVisible()
    await expect(page.locator('footer.status-bar')).toBeVisible()

    for (const other of PAGES) {
      if (other.key !== entry.key) {
        await expect(
          page.locator(`[data-page-root="${other.key}"]`)).toBeHidden()
      }
    }
  }
})

test('不产生外部请求与控制台错误', async ({ page }) => {
  const external: string[] = []
  const errors: string[] = []
  page.on('request', (request) => {
    if (!isAllowedRequest(request.url())) {
      external.push(request.url())
    }
  })
  page.on('console', (message) => {
    if (message.type() === 'error') {
      errors.push(message.text())
    }
  })
  page.on('pageerror', (error) => {
    errors.push(String(error))
  })

  await installFakeBridge(page)
  await page.goto('/')
  await expect(page.locator('button[data-page]')).toHaveCount(7)

  for (const entry of PAGES) {
    await page.locator(`button[data-page="${entry.key}"]`).click()
    await expect(
      page.locator(`[data-page-root="${entry.key}"]`)).toBeVisible()
  }

  expect(external).toEqual([])
  expect(errors).toEqual([])
})

test('端口前缀伪装请求被判定为外部请求', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    if (!isAllowedRequest(request.url())) {
      external.push(request.url())
    }
  })
  // 51870 端口是允许来源的前缀扩展，字符串前缀相同但 origin 不同，
  // 必须被判定为外部请求而不是放行。
  await page.route('http://127.0.0.1:51870/**', (route) => {
    route.fulfill({ status: 200, contentType: 'text/plain', body: 'ok' })
  })
  await installFakeBridge(page)
  await page.goto('/')
  await page.evaluate(() => fetch('http://127.0.0.1:51870/probe'))
  await expect(page.locator('button[data-page]')).toHaveCount(7)

  expect(external).toContain('http://127.0.0.1:51870/probe')
})

test('userinfo 伪装请求被判定为外部请求', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    if (!isAllowedRequest(request.url())) {
      external.push(request.url())
    }
  })
  // 带 userinfo 的来源伪装：http://127.0.0.1:5187@127.0.0.1:5187
  // 解析后的 origin 与允许来源相同，但 userinfo 使地址可被伪造，
  // 防护判定必须保守拒绝，不得因 origin 相同而放行。
  const masked = 'http://127.0.0.1:5187@127.0.0.1:5187/probe'
  await page.route('**/probe', (route) => {
    route.fulfill({ status: 200, contentType: 'text/plain', body: 'ok' })
  })
  await installFakeBridge(page)
  await page.goto('/')
  const requested = page.waitForRequest('**/probe')
  await page.evaluate((href) => {
    const link = document.createElement('a')
    link.href = href
    document.body.appendChild(link)
    link.click()
  }, masked)
  const req = await requested

  expect(external).toContain(req.url())
  expect(isAllowedRequest(masked)).toBe(false)
})

test('password-only 伪装请求被判定为外部请求', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    if (!isAllowedRequest(request.url())) {
      external.push(request.url())
    }
  })
  // 仅带密码的 userinfo 伪装：http://:pass@127.0.0.1:5187 解析后
  // username 为空但 password 非空，origin 与允许来源相同，
  // 防护判定必须同样保守拒绝，不得因 username 为空而放行。
  const masked = 'http://:pass@127.0.0.1:5187/probe'
  await page.route('**/probe', (route) => {
    route.fulfill({ status: 200, contentType: 'text/plain', body: 'ok' })
  })
  await installFakeBridge(page)
  await page.goto('/')
  const requested = page.waitForRequest('**/probe')
  await page.evaluate((href) => {
    const link = document.createElement('a')
    link.href = href
    document.body.appendChild(link)
    link.click()
  }, masked)
  const req = await requested

  expect(external).toContain(req.url())
  expect(isAllowedRequest(masked)).toBe(false)
})

test('超长文件路径不撑破固定状态栏', async ({ page }) => {
  const longPath = 'C:\\' + '深层 目录\\'.repeat(40) + 'config.yaml'
  await installFakeBridge(page, buildState({ path: longPath }))
  await page.setViewportSize({ width: 900, height: 600 })
  await page.goto('/')

  const footer = page.locator('footer.status-bar')
  await expect(footer).toBeVisible()
  const box = await footer.boundingBox()
  expect(box).not.toBeNull()
  expect(box!.y + box!.height).toBeGreaterThan(590)

  const layout = await footer.evaluate((element) => ({
    scrollWidth: element.scrollWidth,
    clientWidth: element.clientWidth,
    height: element.getBoundingClientRect().height,
  }))
  expect(layout.scrollWidth).toBeLessThanOrEqual(layout.clientWidth)
  expect(layout.height).toBeLessThanOrEqual(40)

  const style = await page.locator('.status-file').evaluate((element) => {
    const computed = getComputedStyle(element)
    return {
      whiteSpace: computed.whiteSpace,
      textOverflow: computed.textOverflow,
      overflow: computed.overflow,
    }
  })
  expect(style.whiteSpace).toBe('nowrap')
  expect(style.textOverflow).toBe('ellipsis')
  expect(style.overflow).toBe('hidden')
})

test('默认窗口首屏可检查并启动，窄窗口七页无需横向滚动', async ({ page }) => {
  await installFakeBridge(page)
  await page.setViewportSize({ width: 900, height: 680 })
  await page.goto('/')
  await expect(page.locator('[data-action="validate"]')).toBeInViewport()
  await expect(page.locator('[data-action="launch_cli"]')).toBeInViewport()
  await page.locator('[data-summary="monitor"]').click()
  await expect(page.locator('[data-field="monitor.target"]')).toBeVisible()
  await page.setViewportSize({ width: 464, height: 320 })
  for (const { key } of PAGES) {
    await page.locator('[data-page="' + key + '"]').click()
    await expect(page.locator('[aria-current="page"]')).toHaveAttribute('data-page', key)
    await expect(page.locator('footer')).toBeInViewport()
    expect(await page.locator('.content').evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0)
  }
})

test('通道弹窗限制背景焦点，Esc 返回触发按钮', async ({ page }) => {
  await installFakeBridge(page)
  await page.goto('/')
  await page.locator('[data-page="push"]').click()
  const add = page.locator('[data-action="add_channel"]')
  await add.click()
  const dialog = page.getByRole('dialog', { name: '添加通道' })
  await expect(dialog).toBeVisible()
  await expect(dialog.locator('select')).toBeFocused()
  await page.locator('[data-page="home"]').evaluate((el: HTMLElement) => el.focus())
  await expect(dialog.locator('select')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(add).toBeFocused()
})

test('稍后处理允许回到草稿并能再次打开冲突确认', async ({ page }) => {
  const state = buildState()
  state.save_status = 'conflict'
  state.transaction = {
    id: 'conflict-1', kind: 'conflict', phase: 'awaiting_choice',
    document: state.document, revision: 0, options: ['reload', 'save_as', 'defer'],
  }
  await installFakeBridge(page, state)
  await page.goto('/')
  const dialog = page.getByRole('dialog', { name: '外部冲突' })
  await expect(dialog.getByText('稍后处理')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await page.locator('[data-page="logs"]').click()
  await expect(page.locator('.status-state')).toHaveText('外部冲突')
  await page.getByText('处理冲突', { exact: true }).click()
  await expect(dialog).toBeVisible()
})

test('覆盖提示可核对完整路径，默认焦点放在取消', async ({ page }) => {
  const state = buildState()
  const path = 'D:/' + '长目录/'.repeat(45) + 'config.yaml'
  state.transaction = {
    id: 'overwrite-1', kind: 'save_as', phase: 'awaiting_overwrite', path,
    document: state.document, revision: 0, options: ['overwrite', 'cancel'],
  }
  await installFakeBridge(page, state)
  await page.setViewportSize({ width: 464, height: 320 })
  await page.goto('/')
  const dialog = page.getByRole('dialog', { name: '确认覆盖文件' })
  await expect(dialog.locator('.dialog-path')).toHaveText(path)
  await expect(dialog.getByText('取消')).toBeFocused()
  expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0)
})
