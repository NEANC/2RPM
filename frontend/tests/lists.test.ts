import { afterEach, describe, expect, it } from 'vitest'
import type { VueWrapper } from '@vue/test-utils'

import type { BridgeCommand } from '../src/bridge/contracts'
import {
  cleanupApps,
  makePageData,
  makeRows,
  makeState,
  makeSummary,
  mountApp,
  settle,
} from './fixtures'

type ActionCommand = Extract<BridgeCommand, { type: 'action' }>
type EditCommand = Extract<BridgeCommand, { type: 'edit' }>

function actionCalls(calls: BridgeCommand[]): ActionCommand[] {
  return calls.filter(
    (command): command is ActionCommand => command.type === 'action')
}

function editCalls(calls: BridgeCommand[]): EditCommand[] {
  return calls.filter(
    (command): command is EditCommand => command.type === 'edit')
}

function namedActions(
  calls: BridgeCommand[],
  name: string,
): ActionCommand[] {
  return actionCalls(calls).filter((command) => command.name === name)
}

function itemIds(wrapper: VueWrapper, list: string): string[] {
  return wrapper.find(`[data-list="${list}"]`)
    .findAll('[data-item-id]')
    .map((row) => row.attributes('data-item-id') ?? '')
}

async function openPage(
  wrapper: VueWrapper,
  page: string,
): Promise<void> {
  await wrapper.find(`button[data-page="${page}"]`).trigger('click')
  await settle()
}

afterEach(() => {
  cleanupApps()
})

describe('稳定列表', () => {
  it('三个列表按 item_id 渲染并发送精确的新增、删除与移动载荷', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await openPage(wrapper, 'screenshot')

    expect(itemIds(wrapper, 'targets')).toEqual(['tgt1', 'tgt2'])
    expect(itemIds(wrapper, 'image_host')).toEqual(['img1', 'img2'])

    await wrapper.find(
      '[data-card="targets"] button[data-action="list_add"]',
    ).trigger('click')
    await settle()
    expect(namedActions(calls, 'list_add').at(-1)?.payload)
      .toEqual({ list: 'targets' })

    await wrapper.find(
      '[data-list="targets"] [data-item-id="tgt2"] '
      + 'button[data-action="list_move"][data-move="up"]',
    ).trigger('click')
    await settle()
    expect(namedActions(calls, 'list_move').at(-1)?.payload)
      .toEqual({ list: 'targets', item_id: 'tgt2', offset: -1 })

    await wrapper.find(
      '[data-list="targets"] [data-item-id="tgt1"] '
      + 'button[data-action="list_delete"]',
    ).trigger('click')
    await settle()
    expect(namedActions(calls, 'list_delete').at(-1)?.payload)
      .toEqual({ list: 'targets', item_id: 'tgt1' })

    await wrapper.find(
      '[data-card="image_host"] button[data-action="list_add"]',
    ).trigger('click')
    await settle()
    expect(namedActions(calls, 'list_add').at(-1)?.payload)
      .toEqual({ list: 'image_host' })

    await wrapper.find(
      '[data-list="image_host"] [data-item-id="img2"] '
      + 'button[data-action="list_delete"]',
    ).trigger('click')
    await settle()
    expect(namedActions(calls, 'list_delete').at(-1)?.payload)
      .toEqual({ list: 'image_host', item_id: 'img2' })

    await openPage(wrapper, 'push')
    expect(itemIds(wrapper, 'channels')).toEqual(['ch1', 'ch2', 'ch3'])
    await wrapper.find(
      '[data-list="channels"] [data-item-id="ch3"] '
      + 'button[data-action="list_move"][data-move="up"]',
    ).trigger('click')
    await settle()
    expect(namedActions(calls, 'list_move').at(-1)?.payload)
      .toEqual({ list: 'channels', item_id: 'ch3', offset: -1 })
    await wrapper.find(
      '[data-list="channels"] [data-item-id="ch1"] '
      + 'button[data-action="list_delete"]',
    ).trigger('click')
    await settle()
    expect(namedActions(calls, 'list_delete').at(-1)?.payload)
      .toEqual({ list: 'channels', item_id: 'ch1' })
  })

  it('目标移动后列表顺序与主页摘要来自新状态', async () => {
    const { wrapper } = await mountApp({
      state: makeState(),
      onAction: (command) => {
        if (command.type !== 'action' || command.name !== 'list_move') {
          return null
        }
        return {
          rows: {
            ...makeRows(),
            'push.screenshot.targets': ['tgt2', 'tgt1'],
          },
          page_data: makePageData({
            summary: makeSummary({
              targets: { count: 2, invalid: false },
              events: [
                {
                  key: 'on_end',
                  title: '目标结束',
                  state: '启用',
                  capture: '条件满足',
                  reasons: [],
                },
              ],
            }),
          }),
        }
      },
    })

    expect(wrapper.find('[data-summary="events"]').text())
      .toContain('未配置有效截图目标')
    await openPage(wrapper, 'screenshot')
    expect(itemIds(wrapper, 'targets')).toEqual(['tgt1', 'tgt2'])

    await wrapper.find(
      '[data-list="targets"] [data-item-id="tgt2"] '
      + 'button[data-action="list_move"][data-move="up"]',
    ).trigger('click')
    await settle()

    expect(itemIds(wrapper, 'targets')).toEqual(['tgt2', 'tgt1'])
    expect(wrapper.find('[data-summary="targets"]').text()).toContain('2 个')
    expect(wrapper.find('[data-summary="events"]').text())
      .not.toContain('未配置有效截图目标')
    expect(wrapper.find('[data-summary="events"]').text())
      .toContain('条件满足')
  })

  it('引用冲突时显示固定提示且不改动顺序与输入', async () => {
    const { wrapper } = await mountApp({
      state: makeState(),
      onAction: (command) => {
        if (command.type === 'action' && command.name === 'list_move') {
          return { status: 'error', code: 'list_reference_conflict' }
        }
        return null
      },
    })
    await openPage(wrapper, 'screenshot')

    const input = wrapper.find(
      'input[data-field="push.screenshot.targets[tgt1].target"]')
    await input.setValue('新的窗口标题')
    await settle()

    await wrapper.find(
      '[data-list="targets"] [data-item-id="tgt2"] '
      + 'button[data-action="list_move"][data-move="up"]',
    ).trigger('click')
    await settle()

    expect(wrapper.text()).toContain('无法同步截图引用，本次未修改')
    expect(itemIds(wrapper, 'targets')).toEqual(['tgt1', 'tgt2'])
    const refreshed = wrapper.find(
      'input[data-field="push.screenshot.targets[tgt1].target"]')
    expect((refreshed.element as HTMLInputElement).value).toBe('新的窗口标题')
  })

  it('图床新增选项不含 catbox，已有 catbox 保留且只提交 token', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await openPage(wrapper, 'screenshot')

    await wrapper.find(
      '[data-card="image_host"] button[data-action="list_add"]',
    ).trigger('click')
    await settle()
    expect(namedActions(calls, 'list_add').at(-1)?.payload)
      .toEqual({ list: 'image_host' })

    const first = wrapper.find('[data-list="image_host"] [data-item-id="img1"]')
    const firstSelect = first.find(
      'select[data-field="push.screenshot.image_host[img1].provider"]')
    const firstOptions = firstSelect.findAll('option')
      .map((option) => option.attributes('value'))
    expect(firstOptions).toEqual(
      ['wmimg', 'beeimg', 'beeimg_cn', 'superbed', 'boltp'])
    expect(firstOptions).not.toContain('catbox')

    const second = wrapper.find('[data-list="image_host"] [data-item-id="img2"]')
    const secondSelect = second.find(
      'select[data-field="push.screenshot.image_host[img2].provider"]')
    expect((secondSelect.element as HTMLSelectElement).value).toBe('catbox')
    expect(secondSelect.findAll('option').map(
      (option) => option.attributes('value'))).toContain('catbox')

    const token = first.find(
      'input[data-field="push.screenshot.image_host[img1].token"]')
    expect(token.attributes('type')).toBe('password')
    await first.find('button[data-action="toggle_secret"]').trigger('click')
    expect(token.attributes('type')).toBe('text')

    await token.setValue('新的凭证')
    await settle()

    const edits = editCalls(calls)
    expect(edits).toHaveLength(1)
    expect(edits[0].field.path)
      .toEqual(['push', 'screenshot', 'image_host', 'token'])
    expect(edits[0].field.item_id).toBe('img1')
    expect(edits[0].raw).toBe('新的凭证')
    expect(edits.some((command) => ['expiration', 'options'].includes(
      command.field.path[command.field.path.length - 1]))).toBe(false)
  })

  it('添加通道弹窗展示 13 项、未选择时禁用且删除不折叠', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await openPage(wrapper, 'push')

    await wrapper.find('button[data-action="add_channel"]').trigger('click')
    await settle()
    const modal = wrapper.find('.modal')
    expect(modal.exists()).toBe(true)
    const options = modal.findAll('select[data-channel-select] option')
    expect(options).toHaveLength(14)
    expect(options.slice(1).map((option) => option.attributes('value')))
      .toContain('smtp')

    const add = modal.find('button[data-action="list_add"]')
    expect(add.attributes('disabled')).toBeDefined()
    await modal.find('select[data-channel-select]').setValue('discord')
    await settle()
    expect(add.attributes('disabled')).toBeUndefined()

    await add.trigger('click')
    await settle()
    expect(namedActions(calls, 'list_add').at(-1)?.payload)
      .toEqual({ list: 'channels', provider: 'discord' })
    expect(wrapper.find('.modal').exists()).toBe(false)

    const row = wrapper.find('[data-list="channels"] [data-item-id="ch3"]')
    await row.find('[data-channel-toggle]').trigger('click')
    await settle()
    expect(row.find(
      'input[data-field="push.push_channel_settings.channels[ch3].host"]',
    ).exists()).toBe(true)
    expect(row.find(
      'input[data-field="push.push_channel_settings.channels[ch3].port"]',
    ).exists()).toBe(true)
    expect(row.find(
      'input[data-field="push.push_channel_settings.channels[ch3].ssl"]',
    ).attributes('type')).toBe('checkbox')

    await row.find('button[data-action="list_delete"]').trigger('click')
    await settle()
    expect(namedActions(calls, 'list_delete').at(-1)?.payload)
      .toEqual({ list: 'channels', item_id: 'ch3' })
    expect(row.find(
      'input[data-field="push.push_channel_settings.channels[ch3].host"]',
    ).exists()).toBe(true)
  })

  it('排序后焦点与输入原文跟随 item_id', async () => {
    const { wrapper } = await mountApp({
      state: makeState(),
      onAction: (command) => {
        if (command.type !== 'action' || command.name !== 'list_move') {
          return null
        }
        return {
          rows: {
            ...makeRows(),
            'push.screenshot.targets': ['tgt2', 'tgt1'],
          },
        }
      },
    })
    await openPage(wrapper, 'screenshot')

    const input = wrapper.find(
      'input[data-field="push.screenshot.targets[tgt1].target"]')
    ;(input.element as HTMLInputElement).focus()
    await input.setValue('保持原文')
    await settle()

    await wrapper.find(
      '[data-list="targets"] [data-item-id="tgt1"] '
      + 'button[data-action="list_move"][data-move="down"]',
    ).trigger('click')
    await settle()

    const active = document.activeElement as HTMLInputElement | null
    const refreshed = wrapper.find(
      'input[data-field="push.screenshot.targets[tgt1].target"]')
    expect(active).toBe(refreshed.element)
    expect(active?.value).toBe('保持原文')
    expect(itemIds(wrapper, 'targets')).toEqual(['tgt2', 'tgt1'])
  })

  it('事件预览只调用一次 preview 并显示模拟标题与截图阻止原因', async () => {
    const { wrapper, calls } = await mountApp({
      state: makeState(),
      onAction: (command) => {
        if (command.type !== 'action' || command.name !== 'preview') {
          return null
        }
        return {
          page_data: makePageData({
            preview: {
              template_key: 'on_end',
              title: '[模拟] 目标结束',
              content: '[模拟] 进程已结束',
              conditions: {
                enabled: false,
                channels: true,
                references: true,
                targets: true,
              },
              error: '',
            },
          }),
        }
      },
    })
    await openPage(wrapper, 'push')

    const row = wrapper.find('[data-page-root="push"] [data-event="on_end"]')
    await row.find('button[data-action="edit_message"]').trigger('click')
    await settle()
    await row.find('button[data-action="preview"]').trigger('click')
    await settle()

    const previews = namedActions(calls, 'preview')
    expect(previews).toHaveLength(1)
    expect(previews[0].payload).toEqual({ template_key: 'on_end' })
    expect(namedActions(calls, 'save')).toHaveLength(0)
    expect(row.find('[data-preview="title"]').text()).toBe('[模拟] 目标结束')
    expect(row.find('[data-preview="conditions"]').text())
      .toContain('截图被阻止，请检查配置文件')
  })
})
