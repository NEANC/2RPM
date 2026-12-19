import { afterEach, describe, expect, it } from 'vitest'

import type { BridgeCommand } from '../src/bridge/contracts'
import { fieldKey } from '../src/composables/useDraft'
import { activePage } from '../src/shell'
import {
  cleanupApps,
  makePageData,
  makeState,
  makeSummary,
  makeUpdate,
  mountApp,
  settle,
} from './fixtures'

type ActionCommand = Extract<BridgeCommand, { type: 'action' }>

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

function pressCtrlS(): KeyboardEvent {
  const event = new KeyboardEvent('keydown', {
    key: 's',
    ctrlKey: true,
    cancelable: true,
  })
  window.dispatchEvent(event)
  return event
}

afterEach(() => {
  cleanupApps()
})

describe('七页外壳', () => {
  it('侧栏七页、设置固定在底部、配置组可展开并切换页面可见性', async () => {
    const { wrapper } = await mountApp({ state: makeState() })

    const pages = wrapper.findAll('button[data-page]')
    expect(pages.map((button) => button.attributes('data-page'))).toEqual([
      'home',
      'monitor',
      'screenshot',
      'push',
      'external',
      'logs',
      'settings',
    ])
    expect(wrapper.find('button[data-page="settings"]').classes())
      .toContain('nav-bottom')

    const group = wrapper.find('[data-config-group]')
    expect(group.findAll('button[data-page]').map(
      (button) => button.attributes('data-page'),
    )).toEqual(['monitor', 'screenshot', 'push', 'external', 'logs'])

    expect(wrapper.find('[data-page-root="home"]').isVisible()).toBe(true)
    await wrapper.find('button[data-page="logs"]').trigger('click')
    await settle()
    expect(wrapper.find('[data-page-root="home"]').isVisible()).toBe(false)
    expect(wrapper.find('[data-page-root="logs"]').isVisible()).toBe(true)

    await group.find('button').trigger('click')
    await settle()
    expect(group.find('button[data-page="monitor"]').isVisible()).toBe(false)
  })

  it('切页保留未提交的输入', async () => {
    const { wrapper } = await mountApp({ state: makeState() })

    const input = wrapper.find('input[data-field="monitor.common.max_wait"]')
    await input.setValue('42')
    await settle()

    await wrapper.find('button[data-page="home"]').trigger('click')
    await settle()
    await wrapper.find('button[data-page="monitor"]').trigger('click')
    await settle()

    expect((input.element as HTMLInputElement).value).toBe('42')
  })
})

describe('设置页', () => {
  it('连续切换不同偏好不会用旧状态覆盖前一次选择', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    const page = wrapper.find('[data-page-root="settings"]')

    await page.find('[data-preference="theme"]').setValue(false)
    await page.find('[data-preference="auto_save"]').setValue(true)
    await settle()

    expect(namedActions(calls, 'set_preferences').map(
      (command) => command.payload)).toEqual([
      { theme: 'light' }, { auto_save: true },
    ])
  })

  it('深色模式与自动保存通过 set_preferences 提交且无材质下拉', async () => {
    const { wrapper, calls } = await mountApp({
      state: makeState(),
      onAction: (command) => {
        if (command.type !== 'action' || command.name !== 'set_preferences') {
          return null
        }
        const payload = command.payload as {
          theme?: 'dark' | 'light'
          auto_save?: boolean
        }
        return {
          page_data: makePageData({
            preferences: {
              theme: payload.theme ?? 'light',
              auto_save: payload.auto_save ?? false,
            },
          }),
        }
      },
    })

    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="settings"]')

    const themeSwitch = page.find('[data-preference="theme"]')
    expect((themeSwitch.element as HTMLInputElement).checked).toBe(true)
    await themeSwitch.setValue(false)
    await settle()

    const themeCall = namedActions(calls, 'set_preferences').at(-1)
    expect(themeCall?.payload).toEqual({ theme: 'light' })
    expect(wrapper.find('.app').attributes('data-theme')).toBe('light')

    const autoSwitch = page.find('[data-preference="auto_save"]')
    await autoSwitch.setValue(true)
    await settle()

    const autoCall = namedActions(calls, 'set_preferences').at(-1)
    expect(autoCall?.payload).toEqual({ auto_save: true })
    expect(page.find('select').exists()).toBe(false)
  })

  it.each(['dark', 'light'] as const)(
    '主题来自页面偏好的 %s 值',
    async (theme) => {
      const { wrapper } = await mountApp({
        state: makeState({
          page_data: makePageData({
            preferences: { theme, auto_save: false },
          }),
        }),
      })
      expect(wrapper.find('.app').attributes('data-theme')).toBe(theme)
    },
  )

  it('打开设置页不发送任何更新动作', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()

    expect(wrapper.find('[data-page-root="settings"]')
      .find('button[data-update="check"]').exists()).toBe(true)
    for (const name of [
      'check_updates',
      'prepare_update',
      'confirm_update',
      'cancel_update',
    ]) {
      expect(namedActions(calls, name)).toHaveLength(0)
    }
  })

  it('预发布开关通过 set_preferences 保存', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    const page = wrapper.find('[data-page-root="settings"]')

    await page.find('[data-preference="allow_prerelease"]').setValue(true)
    await settle()

    expect(namedActions(calls, 'set_preferences').at(-1)?.payload)
      .toEqual({ allow_prerelease: true })
  })

  it.each([['portable', '便携版'], ['installed', '安装版']])(
    '%s 只下载整包，下载完成后才允许确认安装', async (kind, label) => {
      const components = {
        gui: { current: '5.0.0', candidate: '5.0.1' },
        cli: { current: '5.0.0', candidate: '5.0.1' },
      }
      const base = { package_kind: kind, generation: 3, components }
      const { wrapper, calls } = await mountApp({
        state: makeState({ update: makeUpdate({ ...base, phase: 'available' }) }),
        onAction: command => command.type === 'action' && command.name === 'prepare_update'
          ? { update: makeUpdate({ ...base, plan_id: 'bundle-3', phase: 'ready', cancellable: true }) }
          : null,
      })
      const page = wrapper.find('[data-page-root="settings"]')
      expect(page.text()).toContain(label)
      expect(page.find('[data-update-component]').exists()).toBe(false)
      const confirm = page.find('[data-update="confirm"]')
      expect(confirm.attributes('disabled')).toBeDefined()
      await page.find('[data-update="prepare"]').trigger('click')
      await settle()
      expect(namedActions(calls, 'prepare_update').at(-1)?.payload).toEqual({
        generation: 3, components: ['gui', 'cli'], restart_gui: true,
      })
      expect(confirm.attributes('disabled')).toBeUndefined()
      await confirm.trigger('click')
      await settle()
      expect(namedActions(calls, 'confirm_update').at(-1)?.payload)
        .toEqual({ generation: 3, plan_id: 'bundle-3' })
    },
  )

  it('宿主未提供更新检查时只展示发布页入口', async () => {
    const { wrapper } = await mountApp({ state: makeState({
      update: makeUpdate({ install_enabled: false, check_enabled: false }),
    }) })
    const page = wrapper.find('[data-page-root="settings"]')
    expect(page.find('[data-update="check"]').exists()).toBe(false)
    expect(page.find('[data-preference="allow_prerelease"]').exists()).toBe(false)
    expect(page.find('[data-action="open_releases"]').exists()).toBe(true)
  })

  it('安装关闭时只检查更新并按用户点击打开发布页', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState({
      update: makeUpdate({ install_enabled: false, phase: 'available' }),
    }) })
    const page = wrapper.find('[data-page-root="settings"]')
    expect(page.text()).toContain('未发现可用更新')
    expect(page.find('[data-update="prepare"]').exists()).toBe(false)
    expect(page.find('[data-update="confirm"]').exists()).toBe(false)
    expect(namedActions(calls, 'open_external')).toHaveLength(0)
    await page.find('[data-action="open_releases"]').trigger('click')
    await settle()
    expect(namedActions(calls, 'open_external')[0].payload)
      .toEqual({ url: 'https://github.com/NEANC/2RPM/releases' })
  })

  it('无关快照刷新保留用户的组件勾选', async () => {
    const { wrapper } = await mountApp({ state: makeState({
      update: makeUpdate({
        generation: 1, phase: 'available',
        components: { gui: { current: 'v4.0.0', candidate: 'v4.0.1' } },
      }),
    }) })
    const checkbox = wrapper.find('[data-update-component="gui"]')
    await checkbox.setValue(false)
    await wrapper.find('input[data-field="log.max_log_files"]').setValue('31')
    await settle()
    expect(checkbox.element).toHaveProperty('checked', false)
    expect(wrapper.find('[data-update="prepare"]').attributes('disabled')).toBeDefined()
  })

  it('检查、准备与确认按后端状态发送指定负载', async () => {
    const plan = 'a'.repeat(32)
    const { wrapper, calls } = await mountApp({
      state: makeState(),
      onAction: (command) => {
        if (command.type !== 'action') {
          return null
        }
        if (command.name === 'check_updates') {
          return {
            update: makeUpdate({
              generation: 1,
              phase: 'available',
              components: {
                gui: { current: 'v4.0.0', candidate: 'v4.0.1' },
                cli: { current: 'v4.0.0', candidate: 'v4.0.2' },
              },
            }),
          }
        }
        if (command.name === 'prepare_update') {
          return {
            update: makeUpdate({
              generation: 1,
              plan_id: plan,
              phase: 'confirming',
              cancellable: true,
              components: {
                gui: { current: 'v4.0.0', candidate: 'v4.0.1' },
                cli: { current: 'v4.0.0', candidate: 'v4.0.2' },
              },
              confirmation: {
                components: [
                  { component: 'gui', current: 'v4.0.0', candidate: 'v4.0.1' },
                  { component: 'cli', current: 'v4.0.0', candidate: 'v4.0.2' },
                ],
                restart_gui: true,
              },
            }),
          }
        }
        if (command.name === 'confirm_update') {
          return {
            update: makeUpdate({
              generation: 1,
              plan_id: plan,
              phase: 'downloading',
              cancellable: true,
              progress: {
                component: 'gui',
                completed_bytes: 5,
                total_bytes: 10,
              },
            }),
          }
        }
        return null
      },
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="settings"]')

    const prepare = page.find('button[data-update="prepare"]')
    expect(prepare.attributes('disabled')).toBeDefined()
    await page.find('button[data-update="check"]').trigger('click')
    await settle()

    expect(page.find('[data-update-component="gui"]').element)
      .toHaveProperty('checked', true)
    expect(page.find('[data-update-component="cli"]').element)
      .toHaveProperty('checked', true)
    expect(prepare.attributes('disabled')).toBeUndefined()
    await prepare.trigger('click')
    await settle()

    expect(namedActions(calls, 'prepare_update').at(-1)?.payload).toEqual({
      generation: 1,
      components: ['gui', 'cli'],
      restart_gui: true,
    })
    expect(page.text()).toContain('v4.0.1')

    await page.find('button[data-update="confirm"]').trigger('click')
    await settle()

    expect(namedActions(calls, 'confirm_update').at(-1)?.payload).toEqual({
      plan_id: plan,
      generation: 1,
    })
    expect(page.find('button[data-update="confirm"]').attributes('disabled'))
      .toBeDefined()
  })

  it('未知总量显示不确定进度且不出现百分比文本', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        update: makeUpdate({
          generation: 1,
          plan_id: 'b'.repeat(32),
          phase: 'downloading',
          cancellable: true,
          progress: {
            component: 'gui',
            completed_bytes: 512,
            total_bytes: null,
          },
        }),
      }),
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="settings"]')
    const progress = page.find('[data-update-progress]')

    expect(progress.exists()).toBe(true)
    expect(progress.text()).toContain('512')
    expect(progress.text()).not.toContain('%')
    expect(progress.find('.update-progress-track.indeterminate').exists())
      .toBe(true)
  })

  it('复核候选期间显示提示并禁用检查与确认', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        update: makeUpdate({
          generation: 1,
          plan_id: 'f'.repeat(32),
          phase: 'revalidating',
          cancellable: true,
        }),
      }),
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="settings"]')

    expect(page.text()).toContain('正在复核候选')
    expect(page.find('button[data-update="check"]').attributes('disabled'))
      .toBeDefined()
    expect(page.find('button[data-update="prepare"]').attributes('disabled'))
      .toBeDefined()
    expect(page.find('button[data-update="confirm"]').attributes('disabled'))
      .toBeDefined()
    expect(page.find('button[data-update="cancel"]').attributes('disabled'))
      .toBeUndefined()
  })

  it('下载完成只提示等待安装，不宣称更新成功', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        update: makeUpdate({
          generation: 1,
          plan_id: 'c'.repeat(32),
          phase: 'ready',
          progress: {
            component: 'cli',
            completed_bytes: 10,
            total_bytes: 10,
          },
        }),
      }),
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const text = wrapper.find('[data-page-root="settings"]').text()

    expect(text).toContain('下载完成，等待安装')
    expect(text).not.toContain('已更新成功')
    expect(text).not.toContain('更新成功')
  })

  it('安装阶段提示等待重启并禁用全部更新按钮', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        update: makeUpdate({
          generation: 1,
          plan_id: 'f'.repeat(32),
          phase: 'installing',
          cancellable: false,
        }),
      }),
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="settings"]')

    expect(page.text()).toContain('正在安装，请稍后重启界面')
    for (const name of ['check', 'prepare', 'confirm', 'cancel']) {
      expect(page.find(`button[data-update="${name}"]`).attributes('disabled'))
        .toBeDefined()
    }
    expect(page.text()).not.toContain('更新成功')
  })

  it('安装完成提示重启并禁用全部更新按钮', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        update: makeUpdate({
          generation: 1,
          plan_id: 'f'.repeat(32),
          phase: 'installed',
          cancellable: false,
        }),
      }),
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="settings"]')

    expect(page.text()).toContain('更新完成，请重新启动相应程序')
    for (const name of ['check', 'prepare', 'confirm', 'cancel']) {
      expect(page.find(`button[data-update="${name}"]`).attributes('disabled'))
        .toBeDefined()
    }
    expect(page.text()).not.toContain('更新成功')
  })

  it('安装失败终态展示错误并禁用全部更新按钮', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        update: makeUpdate({
          generation: 1,
          plan_id: 'f'.repeat(32),
          phase: 'failed',
          error: {
            code: 'install_rolled_back',
            message: '安装未能完成，已恢复旧版本。',
          },
        }),
      }),
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="settings"]')

    expect(page.text()).toContain('安装未能完成，已恢复旧版本。')
    for (const name of ['check', 'prepare', 'confirm', 'cancel']) {
      expect(page.find(`button[data-update="${name}"]`).attributes('disabled'))
        .toBeDefined()
    }
  })

  it('取消按钮按可取消字段发送计划标识', async () => {
    const plan = 'd'.repeat(32)
    const { wrapper, calls } = await mountApp({
      state: makeState({
        update: makeUpdate({
          generation: 1,
          plan_id: plan,
          phase: 'confirming',
          cancellable: true,
        }),
      }),
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="settings"]')

    const cancel = page.find('button[data-update="cancel"]')
    expect(cancel.attributes('disabled')).toBeUndefined()
    await cancel.trigger('click')
    await settle()

    expect(namedActions(calls, 'cancel_update').at(-1)?.payload)
      .toEqual({ plan_id: plan })
  })

  it('不可取消时取消按钮禁用', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        update: makeUpdate({
          generation: 1,
          plan_id: 'e'.repeat(32),
          phase: 'downloading',
          cancellable: false,
        }),
      }),
    })
    await wrapper.find('button[data-page="settings"]').trigger('click')
    await settle()

    expect(wrapper.find('[data-page-root="settings"]')
      .find('button[data-update="cancel"]').attributes('disabled'))
      .toBeDefined()
  })
})

describe('日志页', () => {
  it('三个字段、目录提示、打开目录与目录选择器', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="logs"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="logs"]')

    expect(page.find('input[data-field="log.log_directory"]').exists())
      .toBe(true)
    expect(page.find('input[data-field="log.max_log_files"]').exists())
      .toBe(true)
    expect(page.find('input[data-field="log.retention_days"]').exists())
      .toBe(true)
    expect(page.text()).toContain('相对路径以程序目录为起点')

    await page.find('button[data-action="open_log_dir"]').trigger('click')
    await settle()
    expect(namedActions(calls, 'open_log_dir')).toHaveLength(1)

    await page.find('button[data-action="select_path"]').trigger('click')
    await settle()
    const select = namedActions(calls, 'select_path').at(-1)
    expect(select?.payload).toEqual({
      purpose: 'directory',
      field: { path: ['log', 'log_directory'], item_id: null },
    })
  })

  it.each([
    ['log_dir_missing', '日志目录不存在，请检查配置。'],
    ['open_failed', '无法打开日志目录'],
  ])('打开目录失败 %s 时显示专用提示', async (code, message) => {
    const { wrapper } = await mountApp({
      state: makeState(),
      onAction: (command) => {
        if (command.type === 'action' && command.name === 'open_log_dir') {
          return { status: 'error', code }
        }
        return null
      },
    })
    await wrapper.find('button[data-page="logs"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="logs"]')

    await page.find('button[data-action="open_log_dir"]').trigger('click')
    await settle()

    expect(page.text()).toContain(message)
  })
})

describe('外部程序页', () => {
  it('三个文件字段、阈值字段与文件选择器，且不含旧字段', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="external"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="external"]')

    expect(page.find('input[data-field="external.on_end"]').exists()).toBe(true)
    expect(page.find('input[data-field="external.on_timeout"]').exists())
      .toBe(true)
    expect(page.find('input[data-field="external.on_wait_timeout"]').exists())
      .toBe(true)
    expect(page.find('input[data-field="monitor.common.timeout_threshold"]')
      .exists()).toBe(true)
    expect(page.find('input[data-field="external.timeout_threshold"]').exists())
      .toBe(false)

    await page.find('button[data-action="select_path"]').trigger('click')
    await settle()
    const select = namedActions(calls, 'select_path').at(-1)
    expect(select?.payload).toEqual({
      purpose: 'file',
      field: { path: ['external', 'on_end'], item_id: null },
    })
  })
})

describe('监视页', () => {
  it('切换目标输入类型时标明当前配置未变且失败后回滚', async () => {
    const { wrapper } = await mountApp({
      state: makeState(),
      onAction: (command) => command.type === 'action'
        && command.name === 'monitor_target_kind'
        ? { status: 'error', code: 'invalid_monitor_target' }
        : null,
    })
    await wrapper.find('button[data-page="monitor"]').trigger('click')
    const page = wrapper.find('[data-page-root="monitor"]')

    await page.find('button[data-kind="task"]').trigger('click')
    await settle()

    expect(page.find('button[data-kind="file"]').classes()).toContain('active')
    expect(page.text()).toContain('操作未完成')
  })

  it('目标类型动作未完成时不排队切回以免清除启动参数', async () => {
    let release: (() => void) | undefined
    const pending = new Promise<void>((resolve) => { release = resolve })
    const { wrapper, fake, calls } = await mountApp({ state: makeState() })
    const original = fake.api.dispatch
    fake.api.dispatch = async (command) => {
      if (command.type === 'action' && command.name === 'monitor_target_kind'
          && (command.payload as { kind: string }).kind === 'task') {
        await pending
        return {
          request_id: command.request_id, status: 'error',
          code: 'invalid_monitor_target', state: fake.current(),
        }
      }
      return original(command)
    }
    await wrapper.find('button[data-page="monitor"]').trigger('click')
    const page = wrapper.find('[data-page-root="monitor"]')
    await page.find('button[data-kind="task"]').trigger('click')
    await page.find('button[data-kind="file"]').trigger('click')
    expect(page.find('button[data-kind="task"]').classes()).toContain('active')
    release?.()
    await settle()

    expect(page.find('button[data-kind="file"]').classes()).toContain('active')
    expect(namedActions(calls, 'monitor_target_kind')).toHaveLength(0)
  })

  it('分段控件写入运行方式，目标类型切换本地生效且不重建输入', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="monitor"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="monitor"]')

    await page.find('button[data-mode="launch"]').trigger('click')
    await settle()
    const modeEdit = calls.find(
      (command): command is Extract<BridgeCommand, { type: 'edit' }> =>
        command.type === 'edit'
        && fieldKey(command.field) === 'monitor.mode')
    expect(modeEdit?.raw).toBe('launch')

    const input = page.find('input[data-field="monitor.target"]')
    const element = input.element
    expect(page.find('button[data-action="select_path"]').exists()).toBe(true)

    await page.find(
      'button[data-action="monitor_target_kind"][data-kind="task"]',
    ).trigger('click')
    await settle()

    const kindCall = namedActions(calls, 'monitor_target_kind').at(-1)
    expect(kindCall?.payload).toEqual({ kind: 'task' })
    expect(page.text()).toContain('计划任务完整路径')
    expect(page.text()).toContain('当前配置仍为程序文件')
    expect(page.find('button[data-action="select_path"]').exists()).toBe(false)
    expect(page.find('input[data-field="monitor.target"]').element).toBe(element)

    await page.find(
      'button[data-action="monitor_target_kind"][data-kind="file"]',
    ).trigger('click')
    await settle()

    const backCall = namedActions(calls, 'monitor_target_kind').at(-1)
    expect(backCall?.payload).toEqual({ kind: 'file' })
    expect(page.find('button[data-action="select_path"]').exists()).toBe(true)
    expect(page.find('input[data-field="monitor.target"]').element).toBe(element)
  })

  it('程序文件目标放大镜发出文件选择请求', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="monitor"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="monitor"]')

    await page.find('button[data-action="select_path"]').trigger('click')
    await settle()
    const select = namedActions(calls, 'select_path').at(-1)
    expect(select?.payload).toEqual({
      purpose: 'file',
      field: { path: ['monitor', 'target'], item_id: null },
    })
  })

  it('隐藏字段不渲染控件，只提示在 YAML 中编辑', async () => {
    const diagnostics = [
      {
        kind: 'issue',
        path: ['monitor', 'launch', 'cwd'],
        code: 'cwd',
        severity: 'warning',
        message: '启动工作目录',
        page: 'monitor',
        item_id: null,
        hidden: true,
      },
      {
        kind: 'issue',
        path: ['push', 'templates', 'on_end', 'capture_screenshot'],
        code: 'capture',
        severity: 'warning',
        message: '截图控制',
        page: 'push',
        item_id: null,
        hidden: true,
      },
    ]
    const { wrapper } = await mountApp({ state: makeState({ diagnostics }) })
    await wrapper.find('button[data-page="monitor"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="monitor"]')

    expect(page.find('input[data-field="monitor.launch.cwd"]').exists())
      .toBe(false)
    expect(
      wrapper.find(
        'input[data-field="push.templates.on_end.capture_screenshot"]',
      ).exists(),
    ).toBe(false)
    expect(page.text()).toContain('该字段需在 YAML 中编辑')
  })

  it('裸进程名目标显示 YAML 编辑提示', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        page_data: makePageData({
          summary: makeSummary({
            monitor: {
              mode: '等待目标运行',
              kind: 'process',
              target: '已配置',
              max_wait: '已配置',
            },
          }),
        }),
      }),
    })
    await wrapper.find('button[data-page="monitor"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="monitor"]')

    expect(page.text()).toContain('此目标需在 YAML 中编辑')
    const input = page.get<HTMLInputElement>('input[data-field="monitor.target"]')
    expect(input.element.readOnly).toBe(true)
    expect(page.find('button[data-action="clear_path"]').exists()).toBe(false)
    await page.get('button[data-kind="file"]').trigger('click')
    await settle()
    expect(input.element.readOnly).toBe(false)
    expect(page.find('button[data-action="select_path"]').exists()).toBe(true)
    expect(page.text()).toContain('当前配置仍为进程名')
  })
})

describe('主页', () => {
  it('摘要来自页面数据并渲染动作与禁用的 CLI 按钮', async () => {
    const { wrapper } = await mountApp({ state: makeState() })
    const page = wrapper.find('[data-page-root="home"]')

    expect(page.find('[data-summary="path"]').text())
      .toContain('configs\\2RPM\\default.yaml')
    expect(page.find('[data-summary="monitor"]').text()).toContain('程序文件')
    expect(page.find('[data-summary="channels"]').text()).toContain('2 个')
    expect(page.find('[data-summary="targets"]').text()).toContain('1 个')

    const events = page.find('[data-summary="events"]')
    expect(events.text()).toContain('条件未满足')
    expect(events.text()).toContain('未配置有效截图目标')
    expect(page.find('[data-summary="external"]').text()).toContain('已配置')
    expect(page.find('[data-summary="counts"]').text()).toContain('启用事件')

    for (const action of ['new', 'open', 'save', 'save_as', 'validate']) {
      expect(page.find(`button[data-action="${action}"]`).exists()).toBe(true)
    }

    const cli = page.find('button[data-action="launch_cli"]')
    expect(cli.exists()).toBe(true)
    expect(cli.attributes('disabled')).toBeUndefined()
    expect(cli.text()).toBe('启动 CLI')
  })

  it('未保存配置显示未保存的新配置', async () => {
    const { wrapper } = await mountApp({
      state: makeState({
        page_data: makePageData({
          summary: makeSummary({
            path: { text: '未保存的新配置', full: '', saved: false },
          }),
        }),
      }),
    })
    expect(wrapper.find('[data-summary="path"]').text())
      .toContain('未保存的新配置')
  })

  it('校验后在另一文档不沿用已校验状态', async () => {
    const { wrapper } = await mountApp({
      state: makeState(),
      onAction: (command) => {
        if (command.type === 'action' && command.name === 'new') {
          return {
            document: { document_id: 'doc-2', generation: 1 },
            revision: 0,
            diagnostics: [],
          }
        }
        return null
      },
    })
    const home = wrapper.find('[data-page-root="home"]')

    await home.find('button[data-action="validate"]').trigger('click')
    await settle()
    expect(home.text()).toContain('未发现问题')

    await home.find('button[data-action="new"]').trigger('click')
    await settle()
    expect(home.text()).toContain('尚未校验当前草稿')
    expect(home.text()).not.toContain('未发现问题')
  })

  it('诊断按页面分组，隐藏项只显示 YAML 提示，点击前往切页并聚焦', async () => {
    const diagnostics = [
      {
        kind: 'issue',
        path: ['monitor', 'target'],
        code: 'target_missing',
        severity: 'error',
        message: '目标位置未填写',
        page: 'monitor',
        item_id: null,
        hidden: false,
      },
      {
        kind: 'issue',
        path: ['monitor', 'launch', 'cwd'],
        code: 'cwd',
        severity: 'warning',
        message: '启动工作目录',
        page: 'monitor',
        item_id: null,
        hidden: true,
      },
      {
        kind: 'notice',
        path: [],
        code: 'auto_save_enabled',
        severity: 'info',
        message: '自动保存已启用',
        page: 'home',
        item_id: null,
        hidden: false,
      },
    ]
    const { wrapper } = await mountApp({ state: makeState({ diagnostics }) })
    const home = wrapper.find('[data-page-root="home"]')

    const items = home.findAll('[data-diagnostic-index]')
    expect(items).toHaveLength(2)
    expect(items[0].attributes('data-page-target')).toBe('monitor')
    expect(items[0].attributes('data-field-target')).toBe('monitor.target')
    expect(items[0].attributes('data-hidden')).toBe('false')
    expect(items[1].attributes('data-hidden')).toBe('true')
    expect(items[1].text()).toContain('需在 YAML 中编辑')
    expect(items[1].find('button').exists()).toBe(false)
    expect(home.text()).toContain('自动保存已启用')

    const monitor = wrapper.find('[data-page-root="monitor"]')
    await monitor.find('.collapse-toggle').trigger('click')
    await settle()
    expect(monitor.find('input[data-field="monitor.target"]').isVisible())
      .toBe(false)

    await items[0].find('button').trigger('click')
    await settle()

    expect(activePage.value).toBe('monitor')
    expect(wrapper.find('[data-page-root="monitor"]').isVisible()).toBe(true)
    const targetInput = monitor.find('input[data-field="monitor.target"]')
    expect(targetInput.isVisible()).toBe(true)
    expect(document.activeElement).toBe(targetInput.element)
  })
})

describe('诊断定位', () => {
  it('推送事件诊断展开事件行并聚焦模板字段', async () => {
    const diagnostics = [
      {
        kind: 'issue',
        path: ['push', 'templates', 'on_end', 'title'],
        code: 'title',
        severity: 'error',
        message: '标题不能为空',
        page: 'push',
        item_id: null,
        hidden: false,
      },
    ]
    const { wrapper } = await mountApp({ state: makeState({ diagnostics }) })
    const home = wrapper.find('[data-page-root="home"]')

    await home.find('[data-diagnostic-index] button').trigger('click')
    await settle()

    expect(activePage.value).toBe('push')
    const field = wrapper.find(
      '[data-page-root="push"] input[data-field="push.templates.on_end.title"]')
    expect(field.isVisible()).toBe(true)
    expect(document.activeElement).toBe(field.element)
  })

  it('推送通道诊断展开通道行并聚焦参数', async () => {
    const diagnostics = [
      {
        kind: 'issue',
        path: ['push', 'push_channel_settings', 'channels', 2, 'host'],
        code: 'host',
        severity: 'error',
        message: '服务器不能为空',
        page: 'push',
        item_id: 'ch3',
        hidden: false,
      },
    ]
    const { wrapper } = await mountApp({ state: makeState({ diagnostics }) })
    const home = wrapper.find('[data-page-root="home"]')

    await home.find('[data-diagnostic-index] button').trigger('click')
    await settle()

    const field = wrapper.find(
      '[data-page-root="push"] '
      + 'input[data-field="push.push_channel_settings.channels[ch3].host"]')
    expect(field.exists()).toBe(true)
    expect(field.isVisible()).toBe(true)
    expect(document.activeElement).toBe(field.element)
  })

  it('截图诊断聚焦对应行的目标字段', async () => {
    const diagnostics = [
      {
        kind: 'issue',
        path: ['push', 'screenshot', 'targets', 1, 'target'],
        code: 'target',
        severity: 'error',
        message: '目标无效',
        page: 'screenshot',
        item_id: 'tgt2',
        hidden: false,
      },
    ]
    const { wrapper } = await mountApp({ state: makeState({ diagnostics }) })
    const home = wrapper.find('[data-page-root="home"]')

    await home.find('[data-diagnostic-index] button').trigger('click')
    await settle()

    expect(activePage.value).toBe('screenshot')
    const field = wrapper.find(
      '[data-page-root="screenshot"] '
      + 'input[data-field="push.screenshot.targets[tgt2].target"]')
    expect(document.activeElement).toBe(field.element)
  })

  it('日志诊断聚焦对应字段', async () => {
    const diagnostics = [
      {
        kind: 'issue',
        path: ['log', 'max_log_files'],
        code: 'max_log_files',
        severity: 'warning',
        message: '最大日志数无效',
        page: 'logs',
        item_id: null,
        hidden: false,
      },
    ]
    const { wrapper } = await mountApp({ state: makeState({ diagnostics }) })
    const home = wrapper.find('[data-page-root="home"]')

    await home.find('[data-diagnostic-index] button').trigger('click')
    await settle()

    expect(activePage.value).toBe('logs')
    const field = wrapper.find(
      '[data-page-root="logs"] input[data-field="log.max_log_files"]')
    expect(document.activeElement).toBe(field.element)
  })
})

describe('截图设置页', () => {
  it('三张卡、两个测试按钮与目标、图床、保留关键控件', async () => {
    const { wrapper } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="screenshot"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="screenshot"]')

    for (const card of ['targets', 'image_host', 'retention']) {
      expect(page.find(`[data-card="${card}"]`).exists()).toBe(true)
    }

    for (const action of ['capture_test', 'upload_test']) {
      const button = page.find(`button[data-action="${action}"]`)
      expect(button.exists()).toBe(true)
      expect(button.attributes('disabled')).toBeUndefined()
    }

    expect(page.find('[data-list="targets"]').exists()).toBe(true)
    expect(page.find('[data-list="image_host"]').exists()).toBe(true)
    expect(page.find(
      'select[data-field="push.screenshot.targets[tgt1].provider"]',
    ).exists()).toBe(true)
    expect(page.find(
      'input[data-field="push.screenshot.targets[tgt1].target"]',
    ).exists()).toBe(true)
    expect(page.find(
      'button[data-action="list_move"][data-move="up"]',
    ).exists()).toBe(true)
    expect(page.find('button[data-action="list_delete"]').exists()).toBe(true)
    expect(page.findAll('button[data-action="list_add"]')).toHaveLength(2)

    const retention = page.find(
      'input[data-field="push.screenshot.retention.enabled"]')
    expect(retention.attributes('type')).toBe('checkbox')
    expect(page.find(
      'input[data-field="push.screenshot.retention.max_days"]',
    ).exists()).toBe(true)

    expect(page.find('[data-field="monitor.launch.cwd"]').exists()).toBe(false)
    expect(page.find(
      '[data-field="push.templates.on_end.capture_screenshot"]',
    ).exists()).toBe(false)
  })
})

describe('消息推送设置页', () => {
  it('四个事件、通道列表与重试字段存在且无截图控制控件', async () => {
    const { wrapper } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="push"]').trigger('click')
    await settle()
    const page = wrapper.find('[data-page-root="push"]')

    for (const event of [
      'on_end',
      'on_timeout',
      'on_wait_timeout',
      'on_external',
    ]) {
      expect(page.find(
        `input[data-field="push.templates.${event}.enable"]`,
      ).exists()).toBe(true)
    }

    const row = page.find('[data-event="on_end"]')
    expect(row.find('button[data-action="edit_message"]').exists()).toBe(true)
    await row.find('button[data-action="edit_message"]').trigger('click')
    await settle()
    expect(row.find(
      'input[data-field="push.templates.on_end.title"]',
    ).exists()).toBe(true)
    expect(row.find(
      'textarea[data-field="push.templates.on_end.content"]',
    ).exists()).toBe(true)
    expect(row.find('button[data-action="preview"]').exists()).toBe(true)
    expect(row.find('button[data-action="insert_variable"]').exists())
      .toBe(true)

    expect(page.find('input[data-field="push.retry.interval"]').exists())
      .toBe(true)
    expect(page.find('input[data-field="push.retry.max_count"]').exists())
      .toBe(true)
    expect(page.find('[data-list="channels"]').exists()).toBe(true)
    expect(page.find('button[data-action="add_channel"]').exists()).toBe(true)
    expect(page.text()).toContain('已配置')
    expect(page.text()).toContain('需要填写参数')
    expect(page.find(
      '[data-field="push.templates.on_end.capture_screenshot"]',
    ).exists()).toBe(false)
  })
})

describe('Ctrl+S', () => {
  it('后端保存期间按钮和快捷键都不重复提交', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState({ save_status: 'saving' }) })
    expect(wrapper.find('[data-action="save"]').attributes('disabled')).toBeDefined()
    pressCtrlS()
    await settle()
    expect(namedActions(calls, 'save')).toHaveLength(0)
  })

  it('普通状态发出保存动作', async () => {
    const { calls } = await mountApp({ state: makeState() })
    const event = pressCtrlS()
    await settle()

    expect(event.defaultPrevented).toBe(true)
    expect(namedActions(calls, 'save')).toHaveLength(1)
  })

  it('输入法组合期间不保存并提示先完成输入', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('input[data-field="log.log_directory"]')
      .trigger('compositionstart')
    await settle()

    pressCtrlS()
    await settle()

    expect(namedActions(calls, 'save')).toHaveLength(0)
    expect(wrapper.text()).toContain('请先完成输入')
  })

  it('确认弹窗期间不保存并提示先处理对话框', async () => {
    const { wrapper, calls } = await mountApp({
      state: makeState({
        transaction: {
          id: 'tx-1',
          kind: 'close',
          document: { document_id: 'doc-1', generation: 1 },
          revision: 1,
          phase: 'awaiting_choice',
          choice: null,
          expected_fingerprint: null,
          options: ['save', 'discard', 'cancel'],
          path: null,
        },
      }),
    })

    pressCtrlS()
    await settle()

    expect(namedActions(calls, 'save')).toHaveLength(0)
    expect(wrapper.text()).toContain('请先处理当前对话框')
  })

  it('页面模态打开期间不保存并提示先处理对话框', async () => {
    const { wrapper, calls } = await mountApp({ state: makeState() })
    await wrapper.find('button[data-page="push"]').trigger('click')
    await settle()
    await wrapper.find('button[data-action="add_channel"]').trigger('click')
    await settle()
    expect(wrapper.find('.modal').exists()).toBe(true)

    pressCtrlS()
    await settle()

    expect(namedActions(calls, 'save')).toHaveLength(0)
    expect(wrapper.text()).toContain('请先处理当前对话框')
  })
})
