import { afterEach, describe, expect, it, vi } from 'vitest'

import type {
  BridgeCommand,
  TestKind,
  TestResultView,
  TestView,
} from '../src/bridge/contracts'
import {
  cleanupApps,
  makeRows,
  makeState,
  makeTestResult,
  makeTestView,
  mountApp,
  settle,
  type FakeActionOverride,
  type MountedApp,
  type StateOverrides,
} from './fixtures'

type ActionCommand = Extract<BridgeCommand, { type: 'action' }>
type ConfirmCommand = Extract<BridgeCommand, { type: 'confirm' }>

function actionCalls(calls: BridgeCommand[]): ActionCommand[] {
  return calls.filter(
    (command): command is ActionCommand => command.type === 'action')
}

function namedActions(
  calls: BridgeCommand[],
  name: string,
): ActionCommand[] {
  return actionCalls(calls).filter((command) => command.name === name)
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

function preparing(
  kind: TestKind,
  phase: string,
  overrides: Partial<TestView> = {},
): TestView {
  return makeTestView({
    stage: 'preparing',
    kind,
    phase,
    transaction_id: 'tx-test',
    options: phase === 'awaiting_parameters'
      ? ['cancel']
      : ['send', 'cancel'],
    ...overrides,
  })
}

function running(kind: TestKind, requestId = 'req-1'): StateOverrides {
  return {
    test: makeTestView({
      active: true,
      stage: 'running',
      kind,
      request_id: requestId,
      options: [],
    }),
  }
}

async function openPage(
  mounted: MountedApp,
  page: 'home' | 'screenshot' | 'push',
): Promise<void> {
  await mounted.wrapper.find(`button[data-page="${page}"]`).trigger('click')
  await settle()
}

function buttonWithText(wrapper: MountedApp['wrapper'], text: string) {
  return wrapper.findAll('button').find(
    (button) => button.text() === text)
}

describe('测试选择弹窗', () => {
  afterEach(() => {
    cleanupApps()
  })

  it('截图要求来源与目标，开始发送精确参数', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type !== 'action') {
        return null
      }
      if (command.name === 'prepare_test') {
        return { test: preparing('capture', 'awaiting_parameters') }
      }
      if (command.name === 'select_test') {
        return running('capture')
      }
      return null
    }
    const mounted = await mountApp({ state: makeState(), onAction })
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="capture_test"]')
      .trigger('click')
    await settle()

    const dialog = mounted.wrapper.find('[data-test-dialog="capture"]')
    expect(dialog.exists()).toBe(true)
    const prepare = namedActions(mounted.calls, 'prepare_test')
    expect(prepare).toHaveLength(1)
    expect(prepare[0].payload).toEqual({ kind: 'capture' })

    const start = dialog.find('[data-test-start]')
    expect(start.exists()).toBe(true)
    expect(start.attributes('disabled')).toBeDefined()

    await dialog.find('[data-test-source="adb"]').trigger('click')
    await dialog.find('[data-test-target]').setValue('127.0.0.1:16384')
    expect(dialog.find('[data-test-start]').attributes('disabled'))
      .toBeUndefined()
    await dialog.find('[data-test-start]').trigger('click')
    await settle()

    const select = namedActions(mounted.calls, 'select_test')
    expect(select).toHaveLength(1)
    expect(select[0].payload).toEqual({
      parameters: { source: 'adb', target: '127.0.0.1:16384' },
      transaction_id: 'tx-test',
    })
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(true)
    expect(mounted.wrapper.find('[data-test-status]').text())
      .toContain('测试运行中')
  })

  it('关闭截图选择弹窗只取消准备，不启动测试', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'prepare_test') {
        return { test: preparing('capture', 'awaiting_parameters') }
      }
      return null
    }
    const mounted = await mountApp({ state: makeState(), onAction })
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="capture_test"]')
      .trigger('click')
    await settle()

    await mounted.wrapper.find('[data-test-dialog="capture"] [data-test-cancel]')
      .trigger('click')
    await settle()

    expect(namedActions(mounted.calls, 'select_test')).toHaveLength(0)
    expect(namedActions(mounted.calls, 'cancel_test')).toHaveLength(1)
    expect(namedActions(mounted.calls, 'cancel_test')[0].payload)
      .toEqual({ transaction_id: 'tx-test' })
    expect(mounted.wrapper.find('[data-test-dialog="capture"]').exists())
      .toBe(false)
  })

  it('选择请求在途时关闭按钮不假装已经阻止启动', async () => {
    let release: (() => void) | undefined
    const pending = new Promise<void>((resolve) => { release = resolve })
    const mounted = await mountApp({
      state: makeState(),
      onAction: (command) => command.type === 'action'
        && command.name === 'prepare_test'
        ? { test: preparing('capture', 'awaiting_parameters') }
        : null,
    })
    const original = mounted.fake.api.dispatch
    mounted.fake.api.dispatch = async (command) => {
      if (command.type === 'action' && command.name === 'select_test') {
        await pending
      }
      return original(command)
    }
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="capture_test"]')
      .trigger('click')
    await settle()
    const dialog = mounted.wrapper.find('[data-test-dialog="capture"]')
    await dialog.find('[data-test-target]').setValue('记事本')
    await dialog.find('[data-test-start]').trigger('click')
    await dialog.find('[data-test-cancel]').trigger('click')

    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('正在启动测试')
    expect(namedActions(mounted.calls, 'cancel_test')).toHaveLength(0)
    release?.()
    await settle()
  })

  it('无路径时提示先保存且只能取消', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'prepare_test') {
        return {
          test: preparing('capture', 'awaiting_path', { options: ['cancel'] }),
        }
      }
      return null
    }
    const mounted = await mountApp({ state: makeState(), onAction })
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="capture_test"]')
      .trigger('click')
    await settle()

    const dialog = mounted.wrapper.find('[data-test-dialog="capture"]')
    expect(dialog.text()).toContain('请先保存配置后再测试')
    expect(dialog.find('[data-test-start]').exists()).toBe(false)
  })

  it('补存等待不渲染空选项确认框，仍可取消', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'prepare_test') {
        return {
          test: preparing('capture', 'awaiting_save', { options: [] }),
        }
      }
      if (command.type === 'action' && command.name === 'cancel_test') {
        return { test: null }
      }
      return null
    }
    const mounted = await mountApp({ state: makeState(), onAction })
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="capture_test"]')
      .trigger('click')
    await settle()

    const dialog = mounted.wrapper.find('[data-test-dialog="capture"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('正在保存配置')
    expect(mounted.wrapper.text()).not.toContain('测试确认')

    await dialog.find('[data-test-cancel]').trigger('click')
    await settle()

    expect(namedActions(mounted.calls, 'cancel_test')).toHaveLength(1)
    expect(mounted.wrapper.find('[data-test-dialog="capture"]').exists())
      .toBe(false)
  })

  it('取消选择图片保持未选择且不提示失败', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'prepare_test') {
        return { test: preparing('upload', 'awaiting_parameters') }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState(),
      onAction,
      chooseImage: async () => null,
    })
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="upload_test"]')
      .trigger('click')
    await settle()

    const dialog = mounted.wrapper.find('[data-test-dialog="upload"]')
    await dialog.find('[data-test-image-button]').trigger('click')
    await settle()

    expect(mounted.wrapper.text()).not.toContain('无法选择图片')
    expect(dialog.find('[data-test-start]').attributes('disabled'))
      .toBeDefined()
  })

  it('上传按顺序列出图床，校验图片并发送精确参数', async () => {
    const chooseImage = vi.fn(async () => 'C:\\Pics\\shot.PNG')
    const onAction: FakeActionOverride = (command) => {
      if (command.type !== 'action') {
        return null
      }
      if (command.name === 'prepare_test') {
        return { test: preparing('upload', 'awaiting_parameters') }
      }
      if (command.name === 'select_test') {
        return running('upload')
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState(),
      onAction,
      chooseImage,
    })
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="upload_test"]')
      .trigger('click')
    await settle()

    const dialog = mounted.wrapper.find('[data-test-dialog="upload"]')
    const hosts = dialog.findAll('[data-test-host]')
    expect(hosts.map((host) => host.attributes('data-test-host')))
      .toEqual(['img1', 'img2'])
    expect(dialog.text()).toContain('01')
    expect(dialog.text()).toContain('beeimg')
    expect(dialog.text()).toContain('catbox')

    expect(dialog.find('[data-test-start]').attributes('disabled'))
      .toBeDefined()
    await dialog.find('[data-test-host="img2"]').setValue()
    expect(mounted.wrapper.find('[data-test-start]').attributes('disabled'))
      .toBeDefined()

    await dialog.find('[data-test-image-button]').trigger('click')
    await settle()
    expect(dialog.find('[data-test-image]').text()).toContain('shot.PNG')
    expect(chooseImage).toHaveBeenCalledWith({
      transaction_id: 'tx-test',
      document: mounted.fake.current().document,
      revision: mounted.fake.current().revision,
    })
    expect(dialog.find('[data-test-start]').attributes('disabled'))
      .toBeUndefined()

    mounted.fake.api.choose_image = async () => 'C:\\Pics\\shot.gif'
    await dialog.find('[data-test-image-button]').trigger('click')
    await settle()
    expect(dialog.text()).toContain('PNG/JPG/JPEG')
    expect(dialog.find('[data-test-start]').attributes('disabled'))
      .toBeDefined()

    mounted.fake.api.choose_image = async () => 'C:\\Pics\\shot.PNG'
    await dialog.find('[data-test-image-button]').trigger('click')
    await settle()
    await dialog.find('[data-test-start]').trigger('click')
    await settle()

    const select = namedActions(mounted.calls, 'select_test')
    expect(select).toHaveLength(1)
    expect(select[0].payload).toEqual({
      parameters: {
        host_item_id: 'img2',
        image_path: 'C:\\Pics\\shot.PNG',
      },
      transaction_id: 'tx-test',
    })
  })

  it('外发确认只有发送才继续，取消不启动', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'prepare_test') {
        return { test: preparing('upload', 'awaiting_parameters') }
      }
      if (command.type === 'action' && command.name === 'select_test') {
        return {
          test: preparing('upload', 'awaiting_send', {
            transaction_id: 'tx-send',
            options: ['send', 'cancel'],
          }),
        }
      }
      if (command.type === 'confirm') {
        const choice = command.choice
        return choice === 'send'
          ? running('upload')
          : { test: null }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState(),
      onAction,
      chooseImage: async () => 'C:\\Pics\\shot.PNG',
    })
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="upload_test"]')
      .trigger('click')
    await settle()

    const dialog = mounted.wrapper.find('[data-test-dialog="upload"]')
    await dialog.find('[data-test-host="img1"]').setValue()
    await dialog.find('[data-test-image-button]').trigger('click')
    await settle()
    await dialog.find('[data-test-start]').trigger('click')
    await settle()

    expect(mounted.wrapper.text()).toContain('发送真实请求')
    const cancel = buttonWithText(mounted.wrapper, '取消')
    expect(cancel).toBeDefined()
    await cancel?.trigger('click')
    await settle()

    const confirms = confirmCalls(mounted.calls)
    expect(confirms).toHaveLength(1)
    expect(confirms[0].transaction_id).toBe('tx-send')
    expect(confirms[0].choice).toBe('cancel')
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(false)
  })

  it('确认发送后进入运行状态', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'prepare_test') {
        return { test: preparing('notify', 'awaiting_parameters') }
      }
      if (command.type === 'action' && command.name === 'select_test') {
        return {
          test: preparing('notify', 'awaiting_send', {
            transaction_id: 'tx-send',
            options: ['send', 'cancel'],
          }),
        }
      }
      if (command.type === 'confirm') {
        return running('notify')
      }
      return null
    }
    const mounted = await mountApp({ state: makeState(), onAction })
    await openPage(mounted, 'push')
    await mounted.wrapper.find('button[data-action="notify_test"]')
      .trigger('click')
    await settle()
    await mounted.wrapper.find('[data-test-start]').trigger('click')
    await settle()

    expect(mounted.wrapper.text()).toContain('发送真实请求')
    const send = buttonWithText(mounted.wrapper, '确认发送')
    expect(send).toBeDefined()
    await send?.trigger('click')
    await settle()

    const confirms = confirmCalls(mounted.calls)
    expect(confirms).toHaveLength(1)
    expect(confirms[0].choice).toBe('send')
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(false)
    const notify = mounted.wrapper.find('button[data-action="notify_test"]')
    expect(notify.attributes('disabled')).toBeDefined()
    expect(notify.text()).toContain('发送中')
  })
})

describe('测试结果弹窗', () => {
  afterEach(() => {
    cleanupApps()
  })

  it('运行中关闭只隐藏，再次点击页顶按钮恢复且不重复执行', async () => {
    let view = makeTestView({
      active: true,
      stage: 'running',
      kind: 'capture',
      request_id: 'req-1',
    })
    const onAction: FakeActionOverride = (command) => {
      if (command.type !== 'action') {
        return null
      }
      if (command.name === 'hide_result') {
        view = { ...view, visible: false }
        return { test: view }
      }
      if (command.name === 'show_result') {
        view = { ...view, visible: true }
        return { test: view }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState({ test: view }),
      onAction,
    })
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(true)
    expect(mounted.wrapper.find('[data-test-status]').text())
      .toContain('测试运行中')

    await mounted.wrapper.find('[data-test-close]').trigger('click')
    await settle()
    expect(namedActions(mounted.calls, 'hide_result')).toHaveLength(1)
    expect(namedActions(mounted.calls, 'cancel_test')).toHaveLength(0)
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(false)

    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="capture_test"]')
      .trigger('click')
    await settle()

    expect(namedActions(mounted.calls, 'prepare_test')).toHaveLength(0)
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(true)
  })

  it('结果弹窗关闭只隐藏，重开后仍显示同一结果', async () => {
    let view = makeTestView({
      stage: 'idle',
      kind: 'capture',
      visible: true,
      result: makeTestResult({
        kind: 'capture',
        status: 'failure',
        problem: '截图失败',
        solution: '请检查窗口标题',
      }),
    })
    const onAction: FakeActionOverride = (command) => {
      if (command.type !== 'action') {
        return null
      }
      if (command.name === 'hide_result') {
        view = { ...view, visible: false }
        return { test: view }
      }
      if (command.name === 'show_result') {
        view = { ...view, visible: true }
        return { test: view }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState({ test: view }),
      onAction,
    })
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(true)

    await mounted.wrapper.find('[data-test-close]').trigger('click')
    await settle()
    expect(namedActions(mounted.calls, 'hide_result')).toHaveLength(1)
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(false)

    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="capture_test"]')
      .trigger('click')
    await settle()

    expect(namedActions(mounted.calls, 'prepare_test')).toHaveLength(0)
    expect(namedActions(mounted.calls, 'show_result')).toHaveLength(1)
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(true)
  })

  it('文档切换后结果弹窗与测试状态清除', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'launch_cli') {
        return {
          test: null,
          document: { document_id: 'doc-1', generation: 2 },
        }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState({
        test: makeTestView({
          stage: 'idle',
          kind: 'capture',
          visible: true,
          result: makeTestResult({ kind: 'capture', status: 'success' }),
        }),
      }),
      onAction,
    })
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(true)

    await mounted.wrapper.find('button[data-action="launch_cli"]')
      .trigger('click')
    await settle()

    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(false)
    expect(mounted.wrapper.find('[data-test-dialog]').exists()).toBe(false)
  })

  it('测试进行中禁用其他测试入口', async () => {
    const mounted = await mountApp({
      state: makeState(running('capture')),
    })
    await openPage(mounted, 'screenshot')

    const capture = mounted.wrapper.find('button[data-action="capture_test"]')
    const upload = mounted.wrapper.find('button[data-action="upload_test"]')
    expect(capture.attributes('disabled')).toBeUndefined()
    expect(upload.attributes('disabled')).toBeDefined()

    await openPage(mounted, 'push')
    expect(mounted.wrapper.find('button[data-action="notify_test"]')
      .attributes('disabled')).toBeDefined()
  })

  it('结果弹窗期间 Ctrl+S 不保存', async () => {
    const mounted = await mountApp({
      state: makeState({
        test: makeTestView({
          stage: 'idle',
          kind: 'capture',
          visible: true,
          result: makeTestResult({ kind: 'capture', status: 'failure' }),
        }),
      }),
    })
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(true)

    pressCtrlS()
    await settle()

    expect(namedActions(mounted.calls, 'save')).toHaveLength(0)
    expect(mounted.wrapper.text()).toContain('请先处理当前对话框')
  })

  it('重试回到选择弹窗并清空旧参数', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type !== 'action') {
        return null
      }
      if (command.name === 'retry_test') {
        return {
          test: preparing('capture', 'awaiting_parameters', {
            transaction_id: 'tx-retry',
          }),
        }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState({
        test: makeTestView({
          stage: 'idle',
          kind: 'capture',
          visible: true,
          result: makeTestResult({ kind: 'capture', status: 'failure' }),
        }),
      }),
      onAction,
    })

    await mounted.wrapper.find('[data-test-retry]').trigger('click')
    await settle()

    expect(namedActions(mounted.calls, 'retry_test')).toHaveLength(1)
    expect(namedActions(mounted.calls, 'prepare_test')).toHaveLength(0)
    const dialog = mounted.wrapper.find('[data-test-dialog="capture"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.find('[data-test-target]').element)
      .toHaveProperty('value', '')
    expect(dialog.find('[data-test-start]').attributes('disabled'))
      .toBeDefined()
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(false)

    await dialog.find('[data-test-cancel]').trigger('click')
    await settle()
    expect(namedActions(mounted.calls, 'cancel_test')[0]?.payload)
      .toEqual({ transaction_id: 'tx-retry' })
  })

  it('运行中取消发送 cancel_test', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'cancel_test') {
        return {
          test: makeTestView({
            active: true,
            stage: 'reaping',
            kind: 'capture',
            request_id: 'req-1',
          }),
        }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState({ test: makeTestView({
        active: true,
        stage: 'running',
        kind: 'capture',
        request_id: 'req-1',
      }) }),
      onAction,
    })

    expect(mounted.wrapper.find('[data-test-status]').text())
      .toContain('测试运行中')
    await mounted.wrapper.find('[data-test-cancel]').trigger('click')
    await settle()

    expect(namedActions(mounted.calls, 'cancel_test')).toHaveLength(1)
    expect(mounted.wrapper.find('[data-test-status]').text())
      .toContain('正在取消')
  })

  it('截图预览使用 data URL，失败显示预览不可用', async () => {
    const success = await mountApp({
      state: makeState({ test: makeTestView({
        stage: 'idle',
        kind: 'capture',
        visible: true,
        result: makeTestResult({
          kind: 'capture',
          status: 'success',
          preview_id: 'preview-1',
        }),
      }) }),
      preview: async () => 'data:image/jpeg;base64,AAAA',
    })
    await settle()
    const image = success.wrapper.find('img[data-test-preview]')
    expect(image.exists()).toBe(true)
    expect(image.attributes('src')).toBe('data:image/jpeg;base64,AAAA')
    cleanupApps()

    const failed = await mountApp({
      state: makeState({ test: makeTestView({
        stage: 'idle',
        kind: 'capture',
        visible: true,
        result: makeTestResult({
          kind: 'capture',
          status: 'success',
          preview_id: 'preview-2',
        }),
      }) }),
      preview: async () => null,
    })
    await settle()
    expect(failed.wrapper.find('img[data-test-preview]').exists()).toBe(false)
    expect(failed.wrapper.text()).toContain('预览不可用')
  })

  it('旧修订结果显示对应先前草稿', async () => {
    const mounted = await mountApp({
      state: makeState({
        revision: 3,
        test: makeTestView({
          stage: 'idle',
          kind: 'upload',
          visible: true,
          result: makeTestResult({
            kind: 'upload',
            revision: 1,
            status: 'success',
            upload_url: 'https://example.com/a.png',
          }),
        }),
      }),
    })
    await settle()

    expect(mounted.wrapper.find('[data-test-stale]').text())
      .toContain('对应先前草稿')
    expect(mounted.wrapper.find('[data-test-url]').text())
      .toContain('https://example.com/a.png')
  })

  it('通知成功结束不显示结果窗，只提示已发送', async () => {
    let view = makeTestView({
      stage: 'idle',
      kind: 'notify',
      visible: true,
      result: makeTestResult({ kind: 'notify', status: 'success' }),
    })
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'hide_result') {
        view = { ...view, visible: false }
        return { test: view }
      }
      return null
    }
    const mounted = await mountApp({
      state: makeState({ test: view }),
      onAction,
    })
    await settle()

    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(false)
    expect(namedActions(mounted.calls, 'hide_result')).toHaveLength(1)
    expect(mounted.wrapper.text()).toContain('测试消息已发送')
  })

  it('通知失败显示通道结果，无通道时入口拦截', async () => {
    const mounted = await mountApp({
      state: makeState({ test: makeTestView({
        stage: 'idle',
        kind: 'notify',
        visible: true,
        result: makeTestResult({
          kind: 'notify',
          status: 'failure',
          problem: '发送失败',
          solution: '请检查通道参数',
          channels: [
            { provider: 'bark', status: 'failure', reason: '令牌无效' },
            { provider: 'dingtalk', status: 'unknown', reason: '读取回执超时' },
          ],
        }),
      }) }),
    })
    await settle()
    expect(mounted.wrapper.find('[data-test-result]').exists()).toBe(true)
    const channels = mounted.wrapper.findAll('[data-test-channel]')
    expect(channels).toHaveLength(2)
    expect(channels[1].text()).toContain('送达状态未知')
    expect(channels[0].text()).toContain('bark')
    expect(channels[0].text()).toContain('令牌无效')
    cleanupApps()

    const empty = await mountApp({
      state: makeState({
        rows: makeRows({ 'push.push_channel_settings.channels': [] }),
      }),
    })
    await openPage(empty, 'push')
    await empty.wrapper.find('button[data-action="notify_test"]').trigger('click')
    await settle()

    expect(empty.wrapper.text()).toContain('请先添加推送通道')
    expect(namedActions(empty.calls, 'prepare_test')).toHaveLength(0)
  })

  it('测试选择弹窗期间 Ctrl+S 不保存', async () => {
    const onAction: FakeActionOverride = (command) => {
      if (command.type === 'action' && command.name === 'prepare_test') {
        return { test: preparing('capture', 'awaiting_parameters') }
      }
      return null
    }
    const mounted = await mountApp({ state: makeState(), onAction })
    await openPage(mounted, 'screenshot')
    await mounted.wrapper.find('button[data-action="capture_test"]')
      .trigger('click')
    await settle()

    pressCtrlS()
    await settle()

    expect(namedActions(mounted.calls, 'save')).toHaveLength(0)
    expect(mounted.wrapper.text()).toContain('请先处理当前对话框')
  })
})
