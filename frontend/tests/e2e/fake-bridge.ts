import channelCatalog from '../channel-catalog.json' with { type: 'json' }
import type { Page } from '@playwright/test'

/**
 * 纯数据假桥接：只证明 DOM 外壳，不加载 Vue 测试工具或真实后端。
 */

const BASE_RAW: Record<string, string | boolean> = {
  'monitor.mode': 'watch',
  'monitor.target': 'C:\\Apps\\demo.exe',
  'monitor.launch.args': '--demo',
  'monitor.launch.cwd': 'C:\\Apps',
  'monitor.common.timeout_interval': '10',
  'monitor.common.loop_interval': '5',
  'monitor.common.timeout_threshold': '3',
  'monitor.common.max_wait': '30',
  'monitor.common.check_interval': '1',
  'monitor.watch.lookback_minutes': '10',
  'external.on_end': 'C:\\Scripts\\on_end.bat',
  'external.on_timeout': 'C:\\Scripts\\on_timeout.bat',
  'external.on_wait_timeout': '',
  'log.log_directory': 'logs',
  'log.max_log_files': '15',
  'log.retention_days': '3',
  'push.screenshot.retention.enabled': true,
  'push.screenshot.retention.max_days': '14',
  'push.retry.interval': '5',
  'push.retry.max_count': '3',
  'push.templates.on_end.enable': true,
  'push.templates.on_end.title': '目标结束',
  'push.templates.on_end.content': '进程 {process_name} 已结束',
  'push.templates.on_end.capture_screenshot': false,
  'push.templates.on_timeout.enable': true,
  'push.templates.on_timeout.title': '运行超时',
  'push.templates.on_timeout.content': '进程 {process_name} 运行超时',
  'push.templates.on_timeout.capture_screenshot': false,
  'push.templates.on_wait_timeout.enable': false,
  'push.templates.on_wait_timeout.title': '等待启动超时',
  'push.templates.on_wait_timeout.content': '已等待 {process_wait_time}',
  'push.templates.on_wait_timeout.capture_screenshot': false,
  'push.templates.on_external.enable': false,
  'push.templates.on_external.title': '外部程序执行通知',
  'push.templates.on_external.content': '外部程序 {external_program_name} 已执行',
  'push.templates.on_external.capture_screenshot': false,
}

const DEFAULT_PATH = 'D:\\2RPM\\configs\\2RPM\\default.yaml'

function summary() {
  return {
    path: {
      text: 'configs\\2RPM\\default.yaml',
      full: DEFAULT_PATH,
      saved: true,
    },
    monitor: {
      mode: '等待目标运行',
      kind: 'process',
      target: '已配置',
      max_wait: '已配置',
    },
    channels: { count: 0, invalid: false },
    targets: { count: 0, invalid: false },
    events: [],
    external: [],
    counts: {
      channels: 0,
      targets: 0,
      enabled_events: 0,
      capture_satisfied: 0,
      external_configured: 0,
    },
  }
}

/** 构造满足七页渲染所需的最小 StateView。 */
export function buildState(
  overrides: { path?: string; theme?: 'dark' | 'light' } = {},
): Record<string, unknown> {
  return {
    document: { document_id: 'doc-e2e', generation: 1 },
    revision: 0,
    acknowledged_seq: 0,
    state_version: 1,
    raw: { ...BASE_RAW },
    rows: {
      'push.screenshot.targets': [],
      'push.screenshot.image_host': [],
      'push.push_channel_settings.channels': [],
    },
    items: {
      'push.screenshot.targets': {},
      'push.screenshot.image_host': {},
      'push.push_channel_settings.channels': {},
    },
    sensitive: [],
    dirty: false,
    save_status: 'saved',
    conflict: null,
    diagnostics: [],
    transaction: null,
    test: null,
    path: overrides.path ?? DEFAULT_PATH,
    page_data: {
      summary: summary(),
      preferences: { theme: overrides.theme ?? 'dark', auto_save: false },
      channel_catalog: structuredClone(channelCatalog),
      image_host_providers: ['catbox'],
      event_variables: {},
      screenshot_variables: [],
      windows: [],
      preview: null,
    },
    launch: null,
  }
}

/** 在页面脚本执行前注入只读假桥接。 */
export async function installFakeBridge(
  page: Page,
  state: Record<string, unknown> = buildState(),
): Promise<void> {
  await page.addInitScript((initial) => {
    const current = initial as Record<string, unknown>
    const api = {
      dispatch: async (command: { request_id?: string }) => ({
        request_id: command.request_id ?? 'fake-request',
        status: 'ok',
        code: 'completed',
        state: current,
      }),
      poll: async () => ({
        state_version: current.state_version as number,
        state: current,
      }),
    }
    Object.assign(window, {
      __TAURI_INTERNALS__: {
        /** 使用实际 IPC 参数对接只读浏览器夹具。 */
        async invoke(name: string, args: { command: { request_id?: string } }) {
          if (name === 'dispatch') return api.dispatch(args.command)
          if (name === 'poll') return api.poll()
          return null
        },
      },
    })
  }, state)
}
