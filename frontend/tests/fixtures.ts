import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'

import App from '../src/App.vue'
import type {
  BridgeCommand,
  RawValue,
  StateView,
} from '../src/bridge/contracts'
import { fieldKey } from '../src/composables/useDraft'
import { resetShell } from '../src/shell'

const BASE_RAW: Record<string, RawValue> = {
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
  'push.templates.on_wait_timeout.enable': false,
  'push.templates.on_external.enable': false,
}

export function makeRaw(
  overrides: Record<string, RawValue> = {},
): Record<string, RawValue> {
  return { ...BASE_RAW, ...overrides }
}

function baseSummary(): Record<string, unknown> {
  return {
    path: {
      text: 'configs\\2RPM\\default.yaml',
      full: 'D:\\2RPM\\configs\\2RPM\\default.yaml',
      saved: true,
    },
    monitor: {
      mode: '等待目标运行',
      kind: 'file',
      target: '已配置',
      max_wait: '已配置',
    },
    channels: { count: 2, invalid: false },
    targets: { count: 1, invalid: false },
    events: [
      {
        key: 'on_end',
        title: '目标结束',
        state: '启用',
        capture: '条件未满足',
        reasons: ['未配置有效截图目标'],
      },
      {
        key: 'on_timeout',
        title: '运行超时',
        state: '启用',
        capture: '条件满足',
        reasons: [],
      },
      {
        key: 'on_wait_timeout',
        title: '等待启动超时',
        state: '关闭',
        capture: '条件未满足',
        reasons: ['事件或事件截图未启用', '未配置已知推送通道'],
      },
      {
        key: 'on_external',
        title: '外部程序执行通知',
        state: '关闭',
        capture: '条件未满足',
        reasons: ['事件或事件截图未启用'],
      },
    ],
    external: [
      { key: 'on_end', title: '目标结束', state: '已配置' },
      { key: 'on_timeout', title: '运行超时', state: '未配置' },
      { key: 'on_wait_timeout', title: '等待启动超时', state: '未配置' },
    ],
    counts: {
      channels: 2,
      targets: 1,
      enabled_events: 2,
      capture_satisfied: 1,
      external_configured: 1,
    },
  }
}

export function makeSummary(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return { ...baseSummary(), ...overrides }
}

const CHANNEL_PROVIDERS: ReadonlyArray<[string, string]> = [
  ['bark', 'Bark'],
  ['discord', 'Discord'],
  ['telegram', 'Telegram'],
  ['serverchan', 'Server酱'],
  ['serverchanturbo', 'Server酱 Turbo'],
  ['wechatworkapp', '企业微信应用'],
  ['wechatworkbot', '企业微信机器人'],
  ['pushplus', 'PushPlus'],
  ['gocqhttp', 'go-cqhttp'],
  ['qmsg', 'Qmsg'],
  ['dingtalk', '钉钉'],
  ['lark', '飞书'],
  ['smtp', 'SMTP 邮件'],
]

function channelCatalog(): Array<Record<string, unknown>> {
  return CHANNEL_PROVIDERS.map(([provider, label]) => ({
    provider,
    label,
    fields: [
      { name: 'token', required: true, secret: true, label: '访问令牌' },
    ],
  }))
}

const COMMON_VARIABLES = [
  { name: 'host_name', label: '主机名称' },
  { name: 'current_time', label: '当前时间' },
  { name: 'short_current_time', label: '短当前时间' },
]

function eventVariables(): Record<string, Array<Record<string, string>>> {
  return {
    on_end: [...COMMON_VARIABLES, { name: 'process_name', label: '进程名称' }],
    on_timeout: [...COMMON_VARIABLES,
      { name: 'process_name', label: '进程名称' }],
    on_wait_timeout: [...COMMON_VARIABLES,
      { name: 'process_wait_time', label: '已等待时长' }],
    on_external: [...COMMON_VARIABLES,
      { name: 'external_program_path', label: '外部程序路径' }],
  }
}

export function makePageData(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    summary: makeSummary(),
    preferences: { theme: 'dark', auto_save: false },
    channel_catalog: channelCatalog(),
    image_host_providers: ['wmimg', 'beeimg', 'beeimg_cn', 'superbed', 'boltp'],
    event_variables: eventVariables(),
    screenshot_variables: [
      { name: 'screenshot', label: '全部截图' },
      { name: 'screenshot_1', label: '截图 1' },
    ],
    windows: ['记事本', '计算器'],
    preview: null,
    ...overrides,
  }
}

export function makeState(overrides: Partial<StateView> = {}): StateView {
  return {
    document: { document_id: 'doc-1', generation: 1 },
    revision: 0,
    acknowledged_seq: 0,
    state_version: 1,
    raw: makeRaw(),
    rows: {},
    items: {},
    sensitive: [],
    dirty: false,
    save_status: 'saved',
    conflict: null,
    diagnostics: [],
    transaction: null,
    test: null,
    path: 'D:\\2RPM\\configs\\2RPM\\default.yaml',
    page_data: makePageData(),
    ...overrides,
  }
}

export type FakeActionOverride = (
  command: BridgeCommand,
  current: StateView,
) => Partial<StateView> | null

export interface FakeBridge {
  api: {
    dispatch: (command: BridgeCommand) => Promise<unknown>
    poll: (afterVersion: number) => Promise<unknown>
  }
  calls: BridgeCommand[]
  current: () => StateView
}

/** 构造记录命令的假桥接；编辑默认写入 raw，动作可自定义状态结果。 */
export function makeApi(options: {
  state: StateView
  onAction?: FakeActionOverride
}): FakeBridge {
  let current = options.state
  const calls: BridgeCommand[] = []

  function applyEdit(
    command: Extract<BridgeCommand, { type: 'edit' }>,
  ): StateView {
    if (command.field.item_id !== null) {
      return {
        ...current,
        acknowledged_seq: command.edit_seq,
        state_version: current.state_version + 1,
        dirty: true,
        save_status: 'dirty',
      }
    }
    const key = fieldKey(command.field)
    return {
      ...current,
      raw: { ...current.raw, [key]: command.raw },
      acknowledged_seq: command.edit_seq,
      state_version: current.state_version + 1,
      dirty: true,
      save_status: 'dirty',
    }
  }

  const api = {
    dispatch: async (command: BridgeCommand) => {
      calls.push(command)
      const override = options.onAction?.(command, current) ?? null
      let next: StateView | null = null
      if (override !== null) {
        next = {
          ...current,
          ...override,
          state_version: current.state_version + 1,
        }
      } else if (command.type === 'edit') {
        next = applyEdit(command)
      }
      if (next !== null) {
        current = next
      }
      return {
        request_id: command.request_id,
        status: 'ok',
        code: 'completed',
        state: current,
      }
    },
    poll: async () => ({
      state_version: current.state_version,
      state: current,
    }),
  }
  return { api, calls, current: () => current }
}

const wrappers: VueWrapper[] = []

export interface MountedApp {
  wrapper: VueWrapper
  calls: BridgeCommand[]
  fake: FakeBridge
}

/** 挂载完整外壳到 document.body，便于断言焦点。 */
export async function mountApp(options: {
  state: StateView
  onAction?: FakeActionOverride
}): Promise<MountedApp> {
  const fake = makeApi(options)
  window.pywebview = { api: fake.api }
  const wrapper = mount(App, { attachTo: document.body })
  wrappers.push(wrapper)
  await flushPromises()
  return { wrapper, calls: fake.calls, fake }
}

/** 等待 Vue 更新与微任务完成。 */
export async function settle(): Promise<void> {
  await flushPromises()
  await nextTick()
}

/** 卸载全部测试挂载并重置外壳状态。 */
export function cleanupApps(): void {
  while (wrappers.length > 0) {
    wrappers.pop()?.unmount()
  }
  delete window.pywebview
  resetShell()
  document.body.innerHTML = ''
}
