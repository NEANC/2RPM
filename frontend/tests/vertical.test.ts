import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from '../src/App.vue'
import { installHost } from './tauri-host'
import type { BridgeCommand, Reply, StateView } from '../src/bridge/contracts'

const wrappers: VueWrapper[] = []

const STATUS_CASES: ReadonlyArray<[string, string]> = [
  ['saved', '已保存'],
  ['dirty', '未保存'],
  ['saving', '保存中'],
  ['failed', '保存失败'],
  ['conflict', '外部冲突'],
  ['unreadable', '磁盘版本未载入'],
]

function state(overrides: Partial<StateView> = {}): StateView {
  return {
    document: { document_id: 'doc-1', generation: 1 },
    revision: 0,
    acknowledged_seq: 0,
    state_version: 1,
    raw: { 'log.max_log_files': '15' },
    rows: {},
    items: {},
    sensitive: [],
    dirty: false,
    save_status: 'saved',
    conflict: null,
    diagnostics: [],
    transaction: null,
    test: null,
    path: null,
    page_data: {},
    launch: null,
    ...overrides,
  }
}

function transaction(overrides: Record<string, unknown> = {}) {
  return {
    id: 'tx-1',
    kind: 'close',
    document: { document_id: 'doc-1', generation: 1 },
    revision: 1,
    phase: 'awaiting_choice',
    choice: null,
    expected_fingerprint: null,
    options: ['save', 'discard', 'cancel'],
    path: null,
    ...overrides,
  }
}

function replyFor(command: BridgeCommand, next: StateView): Reply {
  return {
    request_id: command.request_id,
    status: 'ok',
    code: 'completed',
    state: next,
  }
}

async function mountApp(api: {
  dispatch: (command: BridgeCommand) => Promise<unknown>
  poll: (afterVersion: number) => Promise<unknown>
}) {
  installHost(api)
  const wrapper = mount(App)
  wrappers.push(wrapper)
  await flushPromises()
  return wrapper
}

async function mountAppWithTimers(api: {
  dispatch: (command: BridgeCommand) => Promise<unknown>
  poll: (afterVersion: number) => Promise<unknown>
}) {
  vi.useFakeTimers()
  installHost(api)
  const wrapper = mount(App)
  wrappers.push(wrapper)
  await vi.advanceTimersByTimeAsync(0)
  await nextTick()
  return wrapper
}

function statusText(wrapper: VueWrapper) {
  return wrapper.find('.status-state').text()
}

function numberInput(wrapper: VueWrapper) {
  return wrapper.find('input[data-field="log.max_log_files"]')
}

afterEach(() => {
  while (wrappers.length > 0) {
    wrappers.pop()?.unmount()
  }
  delete window.__TAURI_INTERNALS__
  Object.defineProperty(document, 'hidden', {
    configurable: true,
    value: false,
  })
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('最小纵向链路', () => {
  it.each([false, true])('缓存首次状态到达前的关闭并合并重复通知：%s', async (beforeBridge) => {
    let release!: (value: unknown) => void
    const firstPoll = new Promise<unknown>((resolve) => { release = resolve })
    const commands: BridgeCommand[] = []
    let current = state({ dirty: true, save_status: 'dirty' })
    const api = {
      dispatch: async (command: BridgeCommand) => {
        commands.push(command)
        current = state({ state_version: 2, transaction: transaction() })
        return replyFor(command, current)
      },
      poll: async () => firstPoll,
    }
    if (!beforeBridge) installHost(api)
    const wrapper = mount(App)
    wrappers.push(wrapper)
    await flushPromises()
    window.dispatchEvent(new Event('2rpm-close-requested'))
    window.dispatchEvent(new Event('2rpm-close-requested'))
    if (beforeBridge) {
      installHost(api)
      window.dispatchEvent(new Event('DOMContentLoaded'))
    }
    await flushPromises()
    expect(commands).toEqual([])
    release({ state_version: 1, state: current })
    await flushPromises()
    expect(commands).toMatchObject([{ type: 'action', name: 'close' }])
    expect(commands).toHaveLength(1)
    expect(wrapper.find('.modal').text()).toContain('退出确认')
  })

  it.each([false, true])('原生关闭等待编辑确认并检查新输入：%s', async (changed) => {
    let current = state()
    let release!: () => void
    const gate = new Promise<void>((resolve) => { release = resolve })
    const commands: BridgeCommand[] = []
    const wrapper = await mountApp({
      dispatch: async (command) => {
        commands.push(command)
        if (command.type === 'edit') {
          await gate
          current = state({
            state_version: current.state_version + 1,
            acknowledged_seq: command.edit_seq,
            raw: { 'log.max_log_files': String(command.raw) },
            dirty: true,
          })
        } else {
          current = state({ ...current, state_version: 10, transaction: transaction() })
        }
        return replyFor(command, current)
      },
      poll: async () => ({ state_version: current.state_version, state: current }),
    })
    await numberInput(wrapper).setValue('30')
    await flushPromises()
    window.dispatchEvent(new Event('2rpm-close-requested'))
    window.dispatchEvent(new Event('2rpm-close-requested'))
    await flushPromises()
    expect(commands.map((command) => command.type)).toEqual(['edit'])
    if (changed) await numberInput(wrapper).setValue('31')
    release()
    await flushPromises()
    const actions = commands.filter((command) => command.type === 'action')
    if (changed) {
      expect(actions).toEqual([])
      expect(wrapper.text()).toContain('输入已变化')
    } else {
      expect(actions).toMatchObject([{ name: 'close', acknowledged_seq: 1 }])
      expect(wrapper.find('.modal').text()).toContain('退出确认')
      window.dispatchEvent(new Event('2rpm-close-requested'))
      await flushPromises()
      expect(commands.filter((command) => command.type === 'action')).toHaveLength(1)
    }
  })

  it('原生关闭在输入法组合期间拒绝，完成后可重试', async () => {
    const current = state()
    const dispatch = vi.fn(async (command: BridgeCommand) => replyFor(command, current))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 1, state: current }),
    })
    await numberInput(wrapper).trigger('compositionstart')
    window.dispatchEvent(new Event('2rpm-close-requested'))
    await flushPromises()
    expect(dispatch).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('请先完成输入')
    await numberInput(wrapper).trigger('compositionend')
    await flushPromises()
    window.dispatchEvent(new Event('2rpm-close-requested'))
    await flushPromises()
    expect(dispatch.mock.calls.some(([command]) => command.type === 'action' && command.name === 'close')).toBe(true)
  })

  it('编辑真实字段后显示未保存，保存失败后显示保存失败', async () => {
    let current = state()
    const dispatch = vi.fn(async (command: BridgeCommand) => {
      if (command.type === 'edit') {
        current = state({
          state_version: 2,
          acknowledged_seq: 1,
          raw: { 'log.max_log_files': String(command.raw) },
          dirty: true,
          save_status: 'dirty',
        })
        return replyFor(command, current)
      }
      current = state({
        state_version: 3,
        acknowledged_seq: 1,
        raw: { 'log.max_log_files': '30' },
        dirty: true,
        save_status: 'failed',
      })
      return {
        request_id: command.request_id,
        status: 'error',
        code: 'save_failed',
        state: current,
      }
    })
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: current.state_version, state: current }),
    })

    expect((numberInput(wrapper).element as HTMLInputElement).value).toBe('15')
    await numberInput(wrapper).setValue('30')
    await flushPromises()
    expect(statusText(wrapper)).toBe('未保存')

    await wrapper.find('button[data-action="save"]').trigger('click')
    await flushPromises()
    expect(statusText(wrapper)).toBe('保存失败')
    const types = dispatch.mock.calls.map(
      (call) => (call[0] as BridgeCommand).type)
    expect(types).toEqual(['edit', 'action'])
    const action = dispatch.mock.calls
      .map((call) => call[0] as BridgeCommand)
      .find((command) => command.type === 'action') as {
        acknowledged_seq: number
      }
    expect(action.acknowledged_seq).toBe(1)
  })

  it('冲突提示可见且状态栏显示外部冲突', async () => {
    const conflictState = state({
      state_version: 2,
      save_status: 'conflict',
      dirty: true,
      conflict: { code: 'external_change', message: '磁盘文件已被外部修改。' },
      transaction: transaction({
        kind: 'conflict',
        options: ['reload', 'save_as', 'defer'],
        expected_fingerprint: 'abc',
      }),
    })
    const wrapper = await mountApp({
      dispatch: async (command) => replyFor(command, conflictState),
      poll: async () => ({ state_version: 2, state: conflictState }),
    })

    expect(statusText(wrapper)).toBe('外部冲突')
    const dialog = wrapper.find('.modal')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('外部冲突')
    expect(dialog.text()).toContain('磁盘文件已被外部修改。')
  })

  it('退出确认可见且取消通过桥接确认', async () => {
    const closeState = state({
      state_version: 2,
      dirty: true,
      save_status: 'dirty',
      transaction: transaction(),
    })
    const dispatch = vi.fn(async (command: BridgeCommand) =>
      replyFor(command, state({ state_version: 3 })))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 2, state: closeState }),
    })

    const dialog = wrapper.find('.modal')
    expect(dialog.text()).toContain('退出确认')

    const cancel = dialog.findAll('button').find((button) => button.text() === '取消')
    expect(cancel).toBeDefined()
    await cancel!.trigger('click')
    await flushPromises()

    const confirm = dispatch.mock.calls
      .map((call) => call[0] as BridgeCommand)
      .find((command) => command.type === 'confirm') as {
        transaction_id: string
        choice: string
        document: { document_id: string }
        revision: number
      }
    expect(confirm.transaction_id).toBe('tx-1')
    expect(confirm.choice).toBe('cancel')
    expect(confirm.document.document_id).toBe('doc-1')
    expect(confirm.revision).toBe(1)
  })

  it('确认保存被输入拒绝拦截时显示明确提示', async () => {
    const closeState = state({
      state_version: 2,
      dirty: true,
      save_status: 'dirty',
      transaction: transaction(),
    })
    const dispatch = vi.fn(async (command: BridgeCommand) => command.type === 'edit'
      ? { ...replyFor(command, closeState), status: 'error', code: 'locked' }
      : replyFor(command, closeState))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 2, state: closeState }),
    })
    await numberInput(wrapper).setValue('99')
    await flushPromises()
    const save = wrapper.find('.modal').findAll('button')
      .find((button) => button.text() === '保存并退出')
    expect(save).toBeDefined()
    await save!.trigger('click')
    await flushPromises()
    expect(wrapper.find('.modal [role="alert"]').text())
      .toBe('输入未被后端接受，请重试。')
    expect(dispatch.mock.calls.map(([command]) => command.type)).toEqual(['edit'])
  })

  it('不绘制窗口按钮与拖动区，状态栏独占一行', async () => {
    const wrapper = await mountApp({
      dispatch: async (command) => replyFor(command, state()),
      poll: async () => ({ state_version: 1, state: state() }),
    })

    expect(wrapper.find('.window-controls').exists()).toBe(false)
    expect(wrapper.find('[data-drag-region]').exists()).toBe(false)
    const labels = wrapper.findAll('button').map((button) => button.text())
    expect(labels).not.toContain('最小化')
    expect(labels).not.toContain('最大化')
    expect(labels).not.toContain('还原')
    expect(labels).not.toContain('关闭')

    expect(wrapper.find('.app-shell + .status-bar').exists()).toBe(true)
    expect(wrapper.find('.status-bar button').exists()).toBe(false)

    const candidates = [
      resolve(process.cwd(), 'src', 'styles', 'app.css'),
      resolve(process.cwd(), 'frontend', 'src', 'styles', 'app.css'),
    ]
    const cssPath = candidates.find((candidate) => existsSync(candidate))
    expect(cssPath).toBeDefined()
    const css = readFileSync(cssPath!, 'utf-8')
    expect(css).toMatch(/\.status-bar\s*\{[^}]*flex:\s*0 0 auto/)
    expect(css).toMatch(/\.content\s*\{[^}]*overflow-y:\s*auto/)
    expect(css).not.toContain('-webkit-app-region')
    expect(css).not.toContain('backdrop-filter')
  })

  it.each(STATUS_CASES)('状态栏映射后端状态 %s', async (code, label) => {
    const wrapper = await mountApp({
      dispatch: async (command) => replyFor(command, state({ save_status: code })),
      poll: async () => ({
        state_version: 1,
        state: state({ save_status: code }),
      }),
    })

    expect(statusText(wrapper)).toBe(label)
  })

  it.each(STATUS_CASES)(
    '未确认输入只把已保存降级为未保存（%s）',
    async (code, label) => {
      const dispatch = vi.fn(() => new Promise<never>(() => {}))
      const wrapper = await mountApp({
        dispatch,
        poll: async () => ({
          state_version: 1,
          state: state({ save_status: code }),
        }),
      })

      await numberInput(wrapper).setValue('99')
      await flushPromises()

      expect(statusText(wrapper)).toBe(code === 'saved' ? '未保存' : label)
    })

  it.each(STATUS_CASES)(
    '中文组合输入只把已保存降级为未保存（%s）',
    async (code, label) => {
      const wrapper = await mountApp({
        dispatch: async (command) => replyFor(command, state({ save_status: code })),
        poll: async () => ({
          state_version: 1,
          state: state({ save_status: code }),
        }),
      })

      await numberInput(wrapper).trigger('compositionstart')
      await flushPromises()

      expect(statusText(wrapper)).toBe(code === 'saved' ? '未保存' : label)
    })

  it.each([
    [null, '未保存的新配置', undefined],
    ['D:\\Configs\\2RPM\\custom.yaml', 'custom.yaml', 'D:\\Configs\\2RPM\\custom.yaml'],
    ['configs\\2RPM\\default.yaml', 'default.yaml', 'configs\\2RPM\\default.yaml'],
  ] as const)(
    '状态栏按当前文档路径显示文件信息（%s）',
    async (path, label, title) => {
      const wrapper = await mountApp({
        dispatch: async (command) => replyFor(command, state({ path })),
        poll: async () => ({
          state_version: 1,
          state: state({ path }),
        }),
      })

      expect(wrapper.find('.status-file').text()).toBe(label)
      expect(wrapper.find('.status-file').attributes('title')).toBe(title)
    })

  it('文件信息随文档切换后的路径更新', async () => {
    const scripts: StateView[] = [
      state({ state_version: 1, path: 'D:\\Configs\\2RPM\\first.yaml' }),
      state({
        state_version: 2,
        document: { document_id: 'doc-2', generation: 1 },
        path: 'D:\\Configs\\2RPM\\second.yaml',
      }),
    ]
    let index = 0
    const wrapper = await mountAppWithTimers({
      dispatch: async (command) => replyFor(command, scripts[0]),
      poll: async () => {
        const next = scripts[Math.min(index, scripts.length - 1)]
        index += 1
        return { state_version: next.state_version, state: next }
      },
    })

    expect(wrapper.find('.status-file').text()).toBe('first.yaml')

    await vi.advanceTimersByTimeAsync(220)
    await nextTick()
    expect(wrapper.find('.status-file').text()).toBe('second.yaml')
    expect(wrapper.find('.status-file').attributes('title'))
      .toBe('D:\\Configs\\2RPM\\second.yaml')
  })

  it('轮询版本推进后状态栏随之变化', async () => {
    let current = state({ state_version: 1, save_status: 'saved' })
    const wrapper = await mountAppWithTimers({
      dispatch: async (command) => replyFor(command, current),
      poll: async () => ({
        state_version: current.state_version,
        state: current,
      }),
    })

    expect(statusText(wrapper)).toBe('已保存')

    current = state({ state_version: 2, dirty: true, save_status: 'dirty' })
    await vi.advanceTimersByTimeAsync(220)
    await nextTick()

    expect(statusText(wrapper)).toBe('未保存')
  })

  it('窗口隐藏时跳过轮询', async () => {
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      value: true,
    })
    const poll = vi.fn(async () => ({
      state_version: 1,
      state: state(),
    }))
    const wrapper = await mountAppWithTimers({
      dispatch: async (command) => replyFor(command, state()),
      poll,
    })
    await nextTick()
    const initialCalls = poll.mock.calls.length

    await vi.advanceTimersByTimeAsync(600)
    await nextTick()

    expect(poll).toHaveBeenCalledTimes(initialCalls)
    expect(wrapper.find('.status-state').exists()).toBe(true)
  })

  it('轮询请求未完成时不重叠发送', async () => {
    let calls = 0
    const poll = vi.fn(async () => {
      calls += 1
      if (calls === 1) {
        return { state_version: 1, state: state() }
      }
      return new Promise(() => {})
    })
    const wrapper = await mountAppWithTimers({
      dispatch: async (command) => replyFor(command, state()),
      poll,
    })

    await vi.advanceTimersByTimeAsync(600)
    await nextTick()

    expect(poll).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.status-state').exists()).toBe(true)
  })

  it('桥接缺失时显示可见提示', async () => {
    vi.useFakeTimers()
    const wrapper = mount(App)
    wrappers.push(wrapper)
    await vi.advanceTimersByTimeAsync(5200)
    vi.useRealTimers()
    await flushPromises()

    expect(wrapper.text()).toContain('无法连接本地桥接')
    expect(wrapper.text()).toContain('等待超时')
  })
})
