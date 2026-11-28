import { defineConfig, devices } from '@playwright/test'

// 仅证明 DOM 外壳：先构建，再由配置启动本地生产预览并注入假桥接。
export default defineConfig({
  testDir: './tests/e2e',
  timeout: 30000,
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
  use: {
    ...devices['Desktop Chrome'],
    baseURL: 'http://127.0.0.1:4173',
    headless: true,
    trace: 'off',
  },
  webServer: {
    command: 'npm run preview -- --host 127.0.0.1 --port 4173',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: false,
    timeout: 120000,
  },
})
