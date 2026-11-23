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

const ALLOWED_ORIGIN = 'http://127.0.0.1:4173'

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
    const url = request.url()
    if (!url.startsWith(ALLOWED_ORIGIN) && !url.startsWith('data:')) {
      external.push(url)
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
