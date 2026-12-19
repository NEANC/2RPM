import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'

import App from '../src/App.vue'
import { installHost } from './tauri-host'
import type {
  BridgeCommand,
  LaunchView,
  RawValue,
  StateView,
  TestResultView,
  TestView,
} from '../src/bridge/contracts'
import { fieldKey } from '../src/composables/useDraft'
import { resetShell } from '../src/shell'
import { resetTestFlow } from '../src/test-flow'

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

const DEFAULT_ROWS: Record<string, string[]> = {
  'push.screenshot.targets': ['tgt1', 'tgt2'],
  'push.screenshot.image_host': ['img1', 'img2'],
  'push.push_channel_settings.channels': ['ch1', 'ch2', 'ch3'],
}

export type ItemMap = Record<string, Record<string, Record<string, RawValue>>>

const DEFAULT_ITEMS: ItemMap = {
  'push.screenshot.targets': {
    tgt1: { provider: 'window', target: '记事本', out: 'screenshot_1' },
    tgt2: { provider: 'adb', target: '127.0.0.1:5555', out: 'screenshot_2' },
  },
  'push.screenshot.image_host': {
    img1: {
      provider: 'beeimg',
      token: 'bee-token',
      expiration: '',
      options: 'wmimg,superbed',
      legacy_option: 'keep',
    },
    img2: { provider: 'catbox', token: 'catbox-token', expiration: '' },
  },
  'push.push_channel_settings.channels': {
    ch1: { provider: 'bark', token: 'bark-token' },
    ch2: { provider: 'telegram', token: 'tg-token', chat_id: '' },
    ch3: {
      provider: 'smtp',
      host: 'smtp.example.com',
      port: '465',
      ssl: true,
      user: 'user@example.com',
      password: 'pw',
    },
  },
}

/** 返回截图目标、图床与推送通道的默认行身份。 */
export function makeRows(
  overrides: Record<string, string[]> = {},
): Record<string, string[]> {
  const rows: Record<string, string[]> = {}
  for (const [key, ids] of Object.entries(DEFAULT_ROWS)) {
    rows[key] = [...ids]
  }
  return { ...rows, ...overrides }
}

/** 返回与默认行身份对应的列表项字段。 */
export function makeItems(overrides: ItemMap = {}): ItemMap {
  const items: ItemMap = {}
  for (const [key, entries] of Object.entries(DEFAULT_ITEMS)) {
    items[key] = {}
    for (const [itemId, values] of Object.entries(entries)) {
      items[key][itemId] = { ...values }
    }
  }
  return { ...items, ...overrides }
}

function itemRaw(items: ItemMap): Record<string, RawValue> {
  const raw: Record<string, RawValue> = {}
  for (const [key, entries] of Object.entries(items)) {
    for (const [itemId, values] of Object.entries(entries)) {
      for (const [name, value] of Object.entries(values)) {
        raw[`${key}[${itemId}].${name}`] = value
      }
    }
  }
  return raw
}

export function makeRaw(
  overrides: Record<string, RawValue> = {},
): Record<string, RawValue> {
  return { ...BASE_RAW, ...itemRaw(makeItems()), ...overrides }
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

interface CatalogField {
  name: string
  required: boolean
  secret: boolean
  label: string
}

function field(
  name: string,
  label: string,
  required = true,
  secret = false,
): CatalogField {
  return { name, label, required, secret }
}

const CHANNEL_FIELDS: Record<string, CatalogField[]> = {
  bark: [field('token', '访问令牌', true, true)],
  discord: [field('webhook', 'Webhook 地址', true, true)],
  telegram: [
    field('token', '机器人令牌', true, true),
    field('chat_id', '会话 ID'),
  ],
  serverchan: [field('sckey', '推送密钥', true, true)],
  serverchanturbo: [field('sctkey', '推送密钥', true, true)],
  wechatworkapp: [
    field('corpid', '企业 ID'),
    field('corpsecret', '应用密钥', true, true),
    field('agentid', '应用 ID'),
  ],
  wechatworkbot: [field('webhook', 'Webhook 地址', true, true)],
  pushplus: [field('token', '令牌', true, true)],
  gocqhttp: [
    field('host', '服务地址'),
    field('port', '端口'),
    field('access_token', '访问令牌', false, true),
  ],
  qmsg: [field('key', '推送密钥', true, true)],
  dingtalk: [field('webhook', 'Webhook 地址', true, true)],
  lark: [field('webhook', 'Webhook 地址', true, true)],
  smtp: [
    field('host', '服务器'),
    field('port', '端口', false),
    field('ssl', '启用 SSL', false),
    field('user', '用户'),
    field('password', '密码', true, true),
  ],
}

function channelCatalog(): Array<Record<string, unknown>> {
  return CHANNEL_PROVIDERS.map(([provider, label]) => ({
    provider,
    label,
    fields: CHANNEL_FIELDS[provider].map((entry) => ({ ...entry })),
  }))
}

const COMMON_VARIABLES = [
  { name: 'host_name', label: '主机名称' },
  { name: 'current_time', label: '当前时间' },
  { name: 'short_current_time', label: '短当前时间' },
]

function eventVariables(): Record<string, Array<Record<string, string>>> {
  return {
    on_end: [...COMMON_VARIABLES,
      { name: 'process_name', label: '进程名称' },
      { name: 'process_pid', label: '进程 PID' },
      { name: 'process_run_time', label: '已运行时长' }],
    on_timeout: [...COMMON_VARIABLES,
      { name: 'process_name', label: '进程名称' },
      { name: 'process_pid', label: '进程 PID' },
      { name: 'process_run_time', label: '已运行时长' }],
    on_wait_timeout: [...COMMON_VARIABLES,
      { name: 'process_name', label: '进程名称' },
      { name: 'process_wait_time', label: '已等待时长' }],
    on_external: [...COMMON_VARIABLES,
      { name: 'process_name', label: '进程名称' },
      { name: 'process_pid', label: '进程 PID' },
      { name: 'external_program_name', label: '外部程序名称' },
      { name: 'external_program_path', label: '外部程序路径' }],
  }
}

export function makePageData(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    summary: makeSummary(),
    preferences: {
      theme: 'dark',
      auto_save: false,
      allow_prerelease: false,
    },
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

export type StateOverrides = Omit<Partial<StateView>, 'test' | 'launch'> & {
  test?: TestView | null
  launch?: LaunchView | null
}

export function makeState(overrides: StateOverrides = {}): StateView {
  return {
    document: { document_id: 'doc-1', generation: 1 },
    revision: 0,
    acknowledged_seq: 0,
    state_version: 1,
    raw: makeRaw(),
    rows: makeRows(),
    items: makeItems(),
    sensitive: [],
    dirty: false,
    save_status: 'saved',
    conflict: null,
    diagnostics: [],
    transaction: null,
    test: null,
    path: 'D:\\2RPM\\configs\\2RPM\\default.yaml',
    page_data: makePageData(),
    launch: null,
    update: null,
    ...overrides,
  } as unknown as StateView
}

/** 返回默认更新状态视图。 */
export function makeUpdate(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    generation: 0,
    plan_id: null,
    phase: 'idle',
    components: {
      gui: { current: null, candidate: null },
      cli: { current: null, candidate: null },
    },
    confirmation: null,
    cancellable: false,
    error: null,
    progress: null,
    recovery: null,
    ...overrides,
  }
}

/** 返回默认测试结果视图，字段与后端 state.test.result 一致。 */
export function makeTestResult(
  overrides: Partial<TestResultView> = {},
): TestResultView {
  return {
    kind: 'capture',
    request_id: 'test-req-1',
    document: { document_id: 'doc-1', generation: 1 },
    revision: 0,
    status: 'success',
    problem: '',
    solution: '',
    preview_id: null,
    upload_url: null,
    channels: [],
    ...overrides,
  }
}

/** 返回默认测试状态视图。 */
export function makeTestView(overrides: Partial<TestView> = {}): TestView {
  return {
    active: false,
    stage: 'idle',
    kind: null,
    document: { document_id: 'doc-1', generation: 1 },
    revision: 0,
    transaction_id: null,
    phase: null,
    options: [],
    request_id: null,
    result: null,
    visible: false,
    ...overrides,
  }
}

/** 返回默认启动状态视图。 */
export function makeLaunchView(overrides: Partial<LaunchView> = {}): LaunchView {
  return {
    phase: 'saving',
    transaction_id: 'launch-1',
    document: { document_id: 'doc-1', generation: 1 },
    revision: 0,
    options: [],
    changes: [],
    ...overrides,
  }
}

export interface FakeReplyOverride {
  status: string
  code: string
  state?: StateOverrides
}

export type FakeActionOverride = (
  command: BridgeCommand,
  current: StateView,
) => StateOverrides | FakeReplyOverride | null

function isReplyOverride(value: unknown): value is FakeReplyOverride {
  return typeof value === 'object' && value !== null
    && typeof (value as { status?: unknown }).status === 'string'
}

export interface FakeBridge {
  api: {
    dispatch: (command: BridgeCommand) => Promise<unknown>
    poll: (afterVersion: number) => Promise<unknown>
    preview?: (previewId: string) => Promise<unknown>
    choose_image?: () => Promise<unknown>
  }
  calls: BridgeCommand[]
  current: () => StateView
}

/** 构造记录命令的假桥接；编辑默认写入 raw，动作可自定义状态结果。 */
export function makeApi(options: {
  state: StateView
  onAction?: FakeActionOverride
  preview?: (previewId: string) => Promise<unknown>
  chooseImage?: () => Promise<unknown>
}): FakeBridge {
  let current = options.state
  const calls: BridgeCommand[] = []

  function applyEdit(
    command: Extract<BridgeCommand, { type: 'edit' }>,
  ): StateView {
    const key = fieldKey(command.field)
    const raw = { ...current.raw, [key]: command.raw }
    let items = current.items
    if (command.field.item_id !== null) {
      const listKey = command.field.path.slice(0, -1).join('.')
      const name = command.field.path[command.field.path.length - 1]
      const entries = current.items[listKey] ?? {}
      const entry = entries[command.field.item_id] ?? {}
      items = {
        ...current.items,
        [listKey]: {
          ...entries,
          [command.field.item_id]: { ...entry, [name]: command.raw },
        },
      }
    }
    return {
      ...current,
      raw,
      items,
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
      let status = 'ok'
      let code = 'completed'
      let next: StateView | null = null
      if (isReplyOverride(override)) {
        status = override.status
        code = override.code
        if (override.state !== undefined) {
          next = {
            ...current,
            ...override.state,
            state_version: current.state_version + 1,
          } as unknown as StateView
        }
      } else if (override !== null) {
        next = {
          ...current,
          ...override,
          state_version: current.state_version + 1,
        } as unknown as StateView
      } else if (command.type === 'edit') {
        next = applyEdit(command)
      }
      if (next !== null) {
        current = next
      }
      return {
        request_id: command.request_id,
        status,
        code,
        state: current,
      }
    },
    poll: async () => ({
      state_version: current.state_version,
      state: current,
    }),
    preview: options.preview,
    choose_image: options.chooseImage,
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
  preview?: (previewId: string) => Promise<unknown>
  chooseImage?: () => Promise<unknown>
}): Promise<MountedApp> {
  const fake = makeApi(options)
  installHost(fake.api)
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
  delete window.__TAURI_INTERNALS__
  resetShell()
  resetTestFlow()
  document.body.innerHTML = ''
}
