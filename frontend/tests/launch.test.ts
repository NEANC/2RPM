import { afterEach, describe, expect, it } from 'vitest'

import type { BridgeCommand } from '../src/bridge/contracts'
import {
  cleanupApps,
  makeLaunchView,
  makeState,
  mountApp,
  settle,
  type FakeActionOverride,
} from './fixtures'

type ActionCommand = Extract<BridgeCommand, { type: 'action' }>
type ConfirmCommand = Extract<BridgeCommand, { type: 'confirm' }>

function namedActions(
  calls: BridgeCommand[],
  name: string,
): ActionCommand[] {
  return calls.filter(
    (command): command is ActionCommand => (
      command.type === 'action' && command.name === name))
}

function confirmCalls(calls: BridgeCommand[]): ConfirmCommand[] {
  return calls.filter(
    (command): command is ConfirmCommand => command.type === 'confirm')
}

function pressCtrlS(): KeyboardEvent {
  const event = new KeyboardEvent('keydown', {
    key: 's',
    ctrlKey: true,
    cancelable: true,
  })
  window.dispatchEvent(event)
  return event
}

const CODE_MESSAGES: ReadonlyArray<[string, string]> = [
  ['launched', '已创建 CLI 进程'],
  ['launch_failed', '无法创建 CLI 进程'],
  ['cli_not_found', '未找到匹配的 CLI 程序'],
  ['identity_unavailable', '无法确认 CLI 的组件身份，请使用同一发行系列的 Rust 版程序'],
  ['validation_failed', '配置存在错误，请先修正后再启动'],
  ['no_document', '请先保存配置后再启动 CLI'],
  ['launch_stale', '配置已变化，请重新启动'],
]

describe('启动 CLI', () => {
  afterEach(() => {
    cleanupApps()
  })

  it('按钮启用并按结果码显示提示', async () => {
    let code = 'launched'
    let status = 'ok'
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'launch_cli') {
        return { status, code }
      }
      return null
    }
    const mounted = await mountApp({ state: makeState(), onAction })
    const button = mounted.wrapper.find('button[data-action="launch_cli"]')
    expect(button.exists()).toBe(true)
    expect(button.attributes('disabled')).toBeUndefined()

    for (const [nextCode, message] of CODE_MESSAGES) {
      code = nextCode
      status = nextCode === 'launched' ? 'ok' : 'error'
      await button.trigger('click')
      await settle()
      expect(mounted.wrapper.text()).toContain(message)
    }

    const launches = namedActions(mounted.calls, 'launch_cli')
    expect(launches).toHaveLength(CODE_MESSAGES.length)
    expect(launches[0].payload).toEqual({})

    code = 'launch_cancelled'
    status = 'ok'
    await button.trigger('click')
    await settle()
    expect(mounted.wrapper.text()).not.toContain('已创建 CLI 进程')
  })

  it('保存中禁用启动按钮并提示正在保存', async () => {
    const mounted = await mountApp({
      state: makeState({
        launch: makeLaunchView({ phase: 'saving' }),
      }),
    })

    const button = mounted.wrapper.find('button[data-action="launch_cli"]')
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.text()).toContain('正在保存配置')
  })

  it('规范化确认显示安全差异并发送 confirm', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'confirm') {
        return { status: 'ok', code: 'launched', state: { launch: null } }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState({
        launch: makeLaunchView({
          phase: 'awaiting_normalize',
          transaction_id: 'launch-tx',
          options: ['confirm', 'cancel'],
          changes: [
            {
              path: 'log.max_log_files',
              operation: 'set',
              before: '（空）',
              after: '15',
            },
          ],
        }),
      }),
      onAction,
    })
    await settle()

    const dialog = mounted.wrapper.find('[data-launch-dialog]')
    expect(dialog.exists()).toBe(true)
    const changes = dialog.findAll('[data-launch-change]')
    expect(changes).toHaveLength(1)
    expect(changes[0].text()).toContain('log.max_log_files')
    expect(changes[0].text()).toContain('（空）')
    expect(changes[0].text()).toContain('15')

    await dialog.find('[data-action="confirm_launch"]').trigger('click')
    await settle()

    const confirms = confirmCalls(mounted.calls)
    expect(confirms).toHaveLength(1)
    expect(confirms[0].transaction_id).toBe('launch-tx')
    expect(confirms[0].document).toEqual({ document_id: 'doc-1', generation: 1 })
    expect(confirms[0].revision).toBe(0)
    expect(confirms[0].choice).toBe('confirm')
    expect(mounted.wrapper.find('[data-launch-dialog]').exists()).toBe(false)
    expect(mounted.wrapper.text()).toContain('已创建 CLI 进程')
  })

  it('规范化确认期间 Ctrl+S 不保存', async () => {
    const mounted = await mountApp({
      state: makeState({
        launch: makeLaunchView({
          phase: 'awaiting_normalize',
          transaction_id: 'launch-tx',
          options: ['confirm', 'cancel'],
          changes: [],
        }),
      }),
    })
    await settle()
    expect(mounted.wrapper.find('[data-launch-dialog]').exists()).toBe(true)

    pressCtrlS()
    await settle()

    expect(namedActions(mounted.calls, 'save')).toHaveLength(0)
    expect(mounted.wrapper.text()).toContain('请先处理当前对话框')
  })

  it('规范化取消发送 cancel 且不提示启动成功', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'confirm') {
        return {
          status: 'ok',
          code: 'launch_cancelled',
          state: { launch: null },
        }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState({
        launch: makeLaunchView({
          phase: 'awaiting_normalize',
          options: ['confirm', 'cancel'],
          changes: [],
        }),
      }),
      onAction,
    })
    await settle()

    await mounted.wrapper.find('[data-action="cancel_launch"]').trigger('click')
    await settle()

    const confirms = confirmCalls(mounted.calls)
    expect(confirms).toHaveLength(1)
    expect(confirms[0].choice).toBe('cancel')
    expect(mounted.wrapper.find('[data-launch-dialog]').exists()).toBe(false)
    expect(mounted.wrapper.text()).not.toContain('已创建 CLI 进程')
  })
})
