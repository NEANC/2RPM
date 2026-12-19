import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from '../src/App.vue'
import { installHost } from './tauri-host'
import type { BridgeCommand, Reply, StateView } from '../src/bridge/contracts'

const wrappers: VueWrapper[] = []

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

function numberInput(wrapper: VueWrapper) {
  return wrapper.find('input[data-field="log.max_log_files"]')
}

function editCalls(dispatch: ReturnType<typeof vi.fn>) {
  return dispatch.mock.calls
    .map((call) => call[0] as BridgeCommand)
    .filter((command) => command.type === 'edit')
}

afterEach(() => {
  while (wrappers.length > 0) {
    wrappers.pop()?.unmount()
  }
  delete window.__TAURI_INTERNALS__
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('草稿与输入确认', () => {
  it('组合输入期间阻止动作并提示先完成输入', async () => {
    const dispatch = vi.fn(async (command: BridgeCommand) =>
      replyFor(command, state({ state_version: 2, dirty: true, save_status: 'dirty' })))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 1, state: state() }),
    })
    const input = numberInput(wrapper)

    await input.trigger('compositionstart')
    await input.setValue('12')
    await flushPromises()
    expect(editCalls(dispatch)).toHaveLength(0)

    await wrapper.find('button[data-action="save"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('请先完成输入')
    expect(dispatch).not.toHaveBeenCalled()

    await input.trigger('compositionend')
    await flushPromises()
    expect(editCalls(dispatch)).toHaveLength(1)
    expect((editCalls(dispatch)[0] as { raw: string }).raw).toBe('12')
  })

  it('晚到响应不覆盖较新的本地输入', async () => {
    const pending: Array<(value: unknown) => void> = []
    const dispatch = vi.fn((command: BridgeCommand) =>
      new Promise((resolve) => { pending.push(resolve) }))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 1, state: state() }),
    })
    const input = numberInput(wrapper)

    await input.setValue('1')
    await input.setValue('12')
    await flushPromises()
    expect(pending).toHaveLength(1)

    pending[0](replyFor(dispatch.mock.calls[0][0] as BridgeCommand, state({
      state_version: 2,
      acknowledged_seq: 1,
      raw: { 'log.max_log_files': '1' },
      dirty: true,
      save_status: 'dirty',
    })))
    await flushPromises()
    expect((input.element as HTMLInputElement).value).toBe('12')
  })

  it('旧文档编辑回复不会回填到已切换的文档', async () => {
    let release: ((reply: unknown) => void) | null = null
    let current = state()
    const dispatch = vi.fn((command: BridgeCommand) =>
      new Promise((resolve) => { release = resolve }))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: current.state_version, state: current }),
    })
    const input = numberInput(wrapper)

    await input.setValue('99')
    await flushPromises()
    current = state({
      document: { document_id: 'doc-2', generation: 1 },
      state_version: 3,
      raw: { 'log.max_log_files': '42' },
    })
    await new Promise((resolve) => setTimeout(resolve, 260))
    await flushPromises()
    release!(replyFor(dispatch.mock.calls[0][0] as BridgeCommand, state({
      state_version: 2,
      acknowledged_seq: 1,
      raw: { 'log.max_log_files': '09' },
    })))
    await flushPromises()
    expect((input.element as HTMLInputElement).value).toBe('42')
  })

  it('切换身份后旧排队输入被拒不污染新字段', async () => {
    let release: ((reply: unknown) => void) | null = null
    let current = state()
    const dispatch = vi.fn((command: BridgeCommand) =>
      new Promise((resolve) => { release = resolve }))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: current.state_version, state: current }),
    })
    const input = numberInput(wrapper)
    await input.setValue('1')
    await input.setValue('12')
    await flushPromises()
    current = state({
      document: { document_id: 'doc-2', generation: 1 },
      state_version: 3,
      raw: { 'log.max_log_files': '42' },
    })
    await new Promise((resolve) => setTimeout(resolve, 260))
    await flushPromises()
    release!({
      ...replyFor(dispatch.mock.calls[0][0] as BridgeCommand, current),
      status: 'error', code: 'stale_document',
    })
    await flushPromises()
    expect((input.element as HTMLInputElement).value).toBe('42')
    expect(wrapper.text()).not.toContain('输入所属配置已切换')
    expect(dispatch).toHaveBeenCalledTimes(1)
  })

  it('旧身份的桥接异常不会显示在新文档', async () => {
    let rejectEdit: ((reason: unknown) => void) | null = null
    let current = state()
    const dispatch = vi.fn(() => new Promise((_resolve, reject) => {
      rejectEdit = reject
    }))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: current.state_version, state: current }),
    })
    await numberInput(wrapper).setValue('99')
    await flushPromises()
    current = state({
      document: { document_id: 'doc-2', generation: 1 },
      state_version: 3,
      raw: { 'log.max_log_files': '42' },
    })
    await new Promise((resolve) => setTimeout(resolve, 260))
    await flushPromises()
    rejectEdit!(new Error('old bridge failed'))
    await flushPromises()
    expect(wrapper.text()).not.toContain('输入未能提交，请稍后重试。')
  })

  it('切换页面保留草稿与选区', async () => {
    const dispatch = vi.fn(async (command: BridgeCommand) =>
      replyFor(command, state({
        state_version: 2,
        acknowledged_seq: 1,
        raw: { 'log.max_log_files': '-' },
        dirty: true,
        save_status: 'dirty',
      })))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 1, state: state() }),
    })
    const input = numberInput(wrapper)

    await input.setValue('-')
    await flushPromises()
    const element = input.element as HTMLInputElement
    element.setSelectionRange(1, 1)

    await wrapper.find('button[data-page="logs"]').trigger('click')
    await wrapper.find('button[data-page="home"]').trigger('click')
    await flushPromises()

    expect(element.value).toBe('-')
    expect(element.selectionStart).toBe(1)
    expect(element.selectionEnd).toBe(1)
  })

  it('首条 ACK 后控件值与后端规范化结果一致', async () => {
    const dispatch = vi.fn(async (command: BridgeCommand) =>
      replyFor(command, state({
        state_version: 2,
        acknowledged_seq: 1,
        raw: { 'log.max_log_files': '15' },
        dirty: true,
        save_status: 'dirty',
      })))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 1, state: state() }),
    })
    const input = numberInput(wrapper)

    await input.setValue('015')
    await flushPromises()

    expect((input.element as HTMLInputElement).value).toBe('15')
  })

  it.each(['12', '012'])('同文档后端字段变化后可重新提交已确认原文 %s', async (raw) => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    let current = state()
    const dispatch = vi.fn(async (command: BridgeCommand) => {
      if (command.type === 'edit') {
        current = state({
          state_version: current.state_version + 1,
          acknowledged_seq: command.edit_seq,
          raw: { 'log.max_log_files': '12' },
        })
      }
      return replyFor(command, current)
    })
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: current.state_version, state: current }),
    })
    const input = numberInput(wrapper)

    await input.setValue(raw)
    await flushPromises()
    expect(editCalls(dispatch)).toHaveLength(1)
    expect((input.element as HTMLInputElement).value).toBe('12')

    current = { ...current, state_version: current.state_version + 1 }
    await vi.advanceTimersByTimeAsync(260)
    await flushPromises()
    await input.setValue(raw)
    await flushPromises()
    expect(editCalls(dispatch)).toHaveLength(1)

    current = {
      ...current,
      state_version: current.state_version + 1,
      raw: { 'log.max_log_files': '42' },
    }
    await vi.advanceTimersByTimeAsync(260)
    await flushPromises()
    expect((input.element as HTMLInputElement).value).toBe('42')

    await input.setValue(raw)
    await flushPromises()
    expect(editCalls(dispatch)).toHaveLength(2)
    expect(editCalls(dispatch)[1]).toMatchObject({
      document: { document_id: 'doc-1', generation: 1 },
      edit_seq: 2,
      raw,
    })
    expect(current.raw['log.max_log_files']).toBe('12')
    expect((input.element as HTMLInputElement).value).toBe('12')
  })

  it('提交失败后相同原文可以重试', async () => {
    let attempt = 0
    const dispatch = vi.fn(async (command: BridgeCommand) => {
      attempt += 1
      if (attempt === 1) {
        return {
          request_id: command.request_id,
          status: 'error',
          code: 'stale_edit',
          state: state({ state_version: 1 }),
        }
      }
      return replyFor(command, state({
        state_version: 2,
        acknowledged_seq: 1,
        raw: { 'log.max_log_files': '12' },
        dirty: true,
        save_status: 'dirty',
      }))
    })
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 1, state: state() }),
    })
    const input = numberInput(wrapper)

    await input.setValue('12')
    await flushPromises()
    expect(dispatch).toHaveBeenCalledTimes(1)

    await input.setValue('12')
    await flushPromises()
    expect(dispatch).toHaveBeenCalledTimes(2)
  })

  it('提交失败后重载值仍能回填控件', async () => {
    let current = state({ state_version: 1 })
    const dispatch = vi.fn(async (command: BridgeCommand) => ({
      request_id: command.request_id,
      status: 'error',
      code: 'locked',
      state: state({ state_version: 1, acknowledged_seq: 0 }),
    }))
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({
        state_version: current.state_version,
        state: current,
      }),
    })
    const input = numberInput(wrapper)

    await input.setValue('99')
    await flushPromises()
    expect((input.element as HTMLInputElement).value).toBe('99')

    current = state({
      state_version: 5,
      acknowledged_seq: 0,
      raw: { 'log.max_log_files': '42' },
      save_status: 'dirty',
    })
    await new Promise((resolve) => setTimeout(resolve, 260))
    await flushPromises()

    expect((input.element as HTMLInputElement).value).toBe('42')
  })

  it('输入被拒后不会继续派发保存动作', async () => {
    const dispatch = vi.fn(async (command: BridgeCommand) => {
      if (command.type === 'edit') {
        return {
          request_id: command.request_id,
          status: 'error',
          code: 'locked',
          state: state(),
        }
      }
      return replyFor(command, state())
    })
    const wrapper = await mountApp({
      dispatch,
      poll: async () => ({ state_version: 1, state: state() }),
    })

    await numberInput(wrapper).setValue('99')
    await flushPromises()
    await wrapper.find('button[data-action="save"]').trigger('click')
    await flushPromises()

    expect(dispatch.mock.calls.map(([command]) => command.type)).toEqual(['edit'])
  })
})
