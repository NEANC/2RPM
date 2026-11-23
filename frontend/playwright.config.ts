import { defineConfig } from '@playwright/test'

// 浏览器层验收只作辅助，不代表原生桌面验收；默认不自动启动开发服务器。
export default defineConfig({
  testDir: './tests/e2e',
  reporter: 'list',
  use: {
    baseURL: 'http://127.0.0.1:4173',
  },
})
