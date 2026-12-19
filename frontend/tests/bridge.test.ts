import { afterEach, describe, expect, it, vi } from 'vitest'

import { BridgeError, createClient, waitForBridge } from '../src/bridge/client'
import { isDocumentKey } from '../src/bridge/contracts'
import type { ActionName, BridgeCommand, FieldRef, Reply, StateView } from '../src/bridge/contracts'

const FIELD: FieldRef = { path: ['log', 'max_log_files'], item_id: null }

function state(overrides: Partial<StateView> = {}): StateView {
  return {
    document: { document_id: 'doc-1', generation: 1 },
    revision: 0,
    acknowledged_seq: 0,
    state_version: 1,
    raw: {},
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

function editReply(command: BridgeCommand, raw: string, overrides: Partial<StateView> = {}): Reply {
  const edit = command as Extract<BridgeCommand, { type: 'edit' }>
  return replyFor(command, state({
    acknowledged_seq: edit.edit_seq,
    state_version: edit.edit_seq + 1,
    raw: { 'log.max_log_files': raw },
    dirty: true,
    save_status: 'dirty',
    ...overrides,
  }))
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('桥接客户端', () => {
  it.each(['取消', '替换事务', '切换文档', '修改修订'])('选择图片期间%s丢弃迟到结果', async (change) => {
    let release!: (value: unknown) => void
    const initial = state()
    const test = {
      kind: 'upload', phase: 'awaiting_parameters', transaction_id: 'upload-1',
      document: initial.document, revision: 0,
    }
    let current = state({ test })
    const client = createClient({
      dispatch: async (command) => replyFor(command, current),
      poll: async () => ({ state_version: current.state_version, state: current }),
      choose_image: () => new Promise((resolve) => { release = resolve }),
    })
    await client.pollOnce()
    const pending = client.chooseImage()
    current = state({
      state_version: 2,
      test: change === '取消' ? null : {
        ...test,
        transaction_id: change === '替换事务' ? 'upload-2' : test.transaction_id,
        document: { ...initial.document, generation: change === '切换文档' ? 2 : 1 },
        revision: change === '修改修订' ? 1 : 0,
      },
    })
    await client.pollOnce()
    release('C:\\Pics\\old.png')
    expect(await pending).toBeNull()
  })

  describe.each(['runAction', 'commitAndRun'] as const)('%s 等待编辑 ACK', (entry) => {
    it.each(
      (['prepare_test', 'select_test', 'retry_test', 'launch_cli', 'new', 'open', 'close', 'save'] as const)
        .flatMap((name) => ['新输入', '改回原值', 'IME 开始后结束', '无新输入'].map(
          (change) => ({ name, change }),
        )),
    )('$name：$change', async ({ name, change }) => {
      const calls: BridgeCommand[] = []
      let release!: (value: unknown) => void
      const client = createClient({
        dispatch: (command: BridgeCommand) => {
          calls.push(command)
          if (command.type === 'edit' && command.edit_seq === 1) {
            return new Promise((resolve) => { release = resolve })
          }
          return Promise.resolve(command.type === 'edit'
            ? editReply(command, command.raw as string)
            : replyFor(command, state()))
        },
        poll: async () => ({ state_version: 1, state: state() }),
      })
      await client.pollOnce()
      const edit = client.sendEdit(FIELD, '30')
      const action = entry === 'runAction'
        ? client.runAction(name)
        : client.commitAndRun(name, {}, [{ commit: async () => { await edit } }])
      const outcome = action.then(() => null, (cause: unknown) => cause)
      await Promise.resolve()
      expect(calls.map((command) => command.type)).toEqual(['edit'])

      const laterEdits: Promise<Reply>[] = []
      if (change === '新输入' || change === '改回原值') {
        laterEdits.push(client.sendEdit(FIELD, '40'))
        if (change === '改回原值') {
          laterEdits.push(client.sendEdit(FIELD, '30'))
        }
      } else if (change === 'IME 开始后结束') {
        client.composing.value = true
        client.composing.value = false
      }
      release(editReply(calls[0], '30'))
      await edit
      const error = await outcome
      await Promise.all(laterEdits)
      const actions = () => calls.filter((command) => command.type === 'action')
      if (name !== 'save' && change !== '无新输入') {
        expect(error).toBeInstanceOf(BridgeError)
        expect(error).toMatchObject({ code: 'input_changed' })
        expect(actions()).toHaveLength(0)
        await client.runAction(name as ActionName)
      } else {
        expect(error).toBeNull()
      }
      expect(actions()).toHaveLength(1)
      expect(actions()[0]).toMatchObject({ name })
    })
  })

  it('拒绝编辑后仍可切换文档并保存新文档', async () => {
    const calls: BridgeCommand[] = []
    const newer = state({
      document: { document_id: 'doc-2', generation: 1 },
      state_version: 4,
    })
    let current = state()
    const api = {
      dispatch: async (command: BridgeCommand) => {
        calls.push(command)
        return command.type === 'edit'
          ? { ...replyFor(command, state()), status: 'error', code: 'locked' }
          : replyFor(command, newer)
      },
      poll: async () => ({ state_version: current.state_version, state: current }),
    }
    const client = createClient(api)
    await client.pollOnce()
    await client.sendEdit(FIELD, '99')
    current = newer
    await client.pollOnce()
    await client.runAction('open')
    await client.runAction('save')
    expect(calls.map((command) => command.type)).toEqual(['edit', 'action', 'action'])
  })

  it('拒绝编辑后另存为与保存确认均不得写入旧草稿', async () => {
    const calls: BridgeCommand[] = []
    const api = {
      dispatch: async (command: BridgeCommand) => {
        calls.push(command)
        return command.type === 'edit'
          ? { ...replyFor(command, state()), status: 'error', code: 'locked' }
          : replyFor(command, state())
      },
      poll: async () => ({ state_version: 1, state: state() }),
    }
    const client = createClient(api)
    await client.pollOnce()
    await client.sendEdit(FIELD, '99')
    await expect(client.runAction('save_as')).rejects.toBeInstanceOf(BridgeError)
    await expect(client.confirm({
      id: 'confirm-1', kind: 'close', document: state().document,
      revision: 0, phase: 'awaiting_choice', choice: null,
      expected_fingerprint: null, options: ['save', 'cancel'], path: null,
    }, 'save')).rejects.toBeInstanceOf(BridgeError)
    await expect(client.confirm({
      id: 'confirm-2', kind: 'save_as', document: state().document,
      revision: 0, phase: 'awaiting_overwrite', choice: null,
      expected_fingerprint: null, options: ['overwrite', 'cancel'], path: null,
    }, 'overwrite')).rejects.toBeInstanceOf(BridgeError)
    expect(calls.map((command) => command.type)).toEqual(['edit'])
  })

  it('保存进行时重复触发不排队，结束后允许再次保存', async () => {
    const dispatch = vi.fn(async (command: BridgeCommand) => replyFor(command, state()))
    const client = createClient({ dispatch, poll: async () => ({ state_version: 1, state: state() }) })
    await client.pollOnce()
    await Promise.all([client.runAction('save'), client.runAction('save')])
    expect(dispatch).toHaveBeenCalledTimes(1)
    await client.runAction('save')
    expect(dispatch).toHaveBeenCalledTimes(2)
  })

  it('重新连接按后端最新确认序号继续编辑', async () => {
    const current = state({ acknowledged_seq: 7 })
    const dispatch = vi.fn(async (command: BridgeCommand) => replyFor(command, current))
    const client = createClient({ dispatch, poll: async () => ({ state_version: 1, state: current }) })
    await client.pollOnce()
    await client.sendEdit(FIELD, '30')
    expect(dispatch.mock.calls[0][0]).toMatchObject({ edit_seq: 8 })
  })

  it('另一字段成功不能掩盖未送达的修改', async () => {
    const dispatch = vi.fn(async (command: BridgeCommand) => replyFor(command, state()))
    dispatch.mockRejectedValueOnce(new Error('offline'))
    const client = createClient({ dispatch, poll: async () => ({ state_version: 1, state: state() }) })
    await client.pollOnce()
    await expect(client.sendEdit(FIELD, '30')).rejects.toThrow()
    await client.sendEdit({ path: ['log', 'retention_days'], item_id: null }, '5')
    expect(client.hasPendingInput.value).toBe(true)
    await expect(client.runAction('save')).rejects.toBeInstanceOf(BridgeError)
    await client.sendEdit(FIELD, '31')
    await client.runAction('save')
    expect(client.hasPendingInput.value).toBe(false)
  })

  it('两次编辑按序发送且 edit_seq 连续', async () => {
    const calls: BridgeCommand[] = []
    const api = {
      dispatch: async (command: BridgeCommand) => {
        calls.push(command)
        return editReply(command, String((command as { raw: string }).raw))
      },
      poll: async () => ({ state_version: 1, state: state() }),
    }
    const client = createClient(api)

    await client.pollOnce()
    const first = client.sendEdit(FIELD, '10')
    const second = client.sendEdit(FIELD, '20')
    await Promise.all([first, second])

    expect(calls.map((call) => call.type)).toEqual(['edit', 'edit'])
    expect(calls.map((call) => (call as { edit_seq: number }).edit_seq))
      .toEqual([1, 2])
  })

  it('动作等待前一条编辑确认后才派发', async () => {
    const calls: BridgeCommand[] = []
    let release: ((value: unknown) => void) | null = null
    const api = {
      dispatch: (command: BridgeCommand) => {
        calls.push(command)
        if (command.type === 'edit') {
          return new Promise((resolve) => { release = resolve })
        }
        return Promise.resolve(replyFor(command, state({
          acknowledged_seq: 1,
          state_version: 3,
        })))
      },
      poll: async () => ({ state_version: 1, state: state() }),
    }
    const client = createClient(api)

    await client.pollOnce()
    const edit = client.sendEdit(FIELD, '30')
    const action = client.runAction('save', {})
    await Promise.resolve()

    expect(calls.map((call) => call.type)).toEqual(['edit'])
    expect(release).not.toBeNull()
    release!(editReply(calls[0], '30', { state_version: 2 }))
    await edit
    await action

    expect(calls.map((call) => call.type)).toEqual(['edit', 'action'])
    expect((calls[1] as { acknowledged_seq: number }).acknowledged_seq)
      .toBe(1)
  })

  it('非法响应抛出错误且不覆盖界面状态', async () => {
    const api = {
      dispatch: async () => ({ status: 'ok' }),
      poll: async () => ({ state_version: 1, state: state() }),
    }
    const client = createClient(api)

    await client.pollOnce()
    const before = client.state.value
    await expect(client.sendEdit(FIELD, 'x')).rejects.toBeInstanceOf(BridgeError)
    expect(client.state.value).toBe(before)
  })

  it('轮询只按更高 state_version 合并，不覆盖新版本', async () => {
    let current: { state_version: number; state: StateView | null } = {
      state_version: 5,
      state: state({ state_version: 5, save_status: 'dirty' }),
    }
    const api = {
      dispatch: async () => ({ status: 'ok' }),
      poll: async () => current,
    }
    const client = createClient(api)

    await client.pollOnce()
    current = { state_version: 5, state: state({ state_version: 5, save_status: 'saved' }) }
    await client.pollOnce()
    expect(client.state.value?.save_status).toBe('dirty')

    current = { state_version: 6, state: state({ state_version: 6, save_status: 'saved' }) }
    await client.pollOnce()
    expect(client.state.value?.save_status).toBe('saved')
  })

  it('桥接缺失时等待超时返回空结果', async () => {
    vi.useFakeTimers()
    const target = {
      addEventListener: () => {},
      removeEventListener: () => {},
    }
    const waiting = waitForBridge(target, 200)
    await vi.advanceTimersByTimeAsync(300)
    await expect(waiting).resolves.toBeNull()
    vi.useRealTimers()
  })

  it('提交当前草稿并等待 ACK 后才执行动作', async () => {
    const calls: BridgeCommand[] = []
    let releaseEdit: ((value: unknown) => void) | null = null
    const api = {
      dispatch: (command: BridgeCommand) => {
        calls.push(command)
        if (command.type === 'edit') {
          return new Promise((resolve) => { releaseEdit = resolve })
        }
        return Promise.resolve(replyFor(command, state({
          acknowledged_seq: 1,
          state_version: 3,
        })))
      },
      poll: async () => ({ state_version: 1, state: state() }),
    }
    const client = createClient(api)

    await client.pollOnce()
    const edit = client.sendEdit(FIELD, '30')
    const action = client.commitAndRun('save', {}, [
      { commit: async () => { await edit } },
    ])
    await Promise.resolve()

    expect(calls.map((call) => call.type)).toEqual(['edit'])
    releaseEdit!(editReply(calls[0], '30', { state_version: 2 }))
    await edit
    const reply = await action

    expect(calls.map((call) => call.type)).toEqual(['edit', 'action'])
    expect((calls[1] as { acknowledged_seq: number }).acknowledged_seq)
      .toBe(1)
    expect(reply.status).toBe('ok')
  })

  it('切换文档后旧排队输入不转发到新文档', async () => {
    const calls: BridgeCommand[] = []
    let releaseFirst: ((value: unknown) => void) | null = null
    let document = { document_id: 'doc-1', generation: 1 }
    let version = 1
    const api = {
      dispatch: (command: BridgeCommand) => {
        calls.push(command)
        if (command.type === 'edit'
            && calls.filter((call) => call.type === 'edit').length === 1) {
          return new Promise((resolve) => { releaseFirst = resolve })
        }
        version += 1
        return Promise.resolve(replyFor(command, state({
          document,
          state_version: version,
        })))
      },
      poll: async () => ({
        state_version: version,
        state: state({ document, state_version: version }),
      }),
    }
    const client = createClient(api)

    await client.pollOnce()
    const first = client.sendEdit(FIELD, '1')
    const second = client.sendEdit(FIELD, '2')
    document = { document_id: 'doc-2', generation: 1 }
    version = 2
    await client.pollOnce()
    releaseFirst!(replyFor(calls[0], state({
      document,
      state_version: 2,
    })))
    await first
    await expect(second).rejects.toMatchObject({ code: 'stale_document' })
    await client.sendEdit(FIELD, '3')

    const edits = calls.filter((call) => call.type === 'edit') as Array<{
      document: { document_id: string }
      edit_seq: number
    }>
    expect(edits).toHaveLength(2)
    expect(edits[1].document.document_id).toBe('doc-2')
    expect(edits[1].edit_seq).toBe(1)
  })

  it('被丢弃的旧文档响应不会重置当前编辑序号', async () => {
    const calls: BridgeCommand[] = []
    let document = { document_id: 'doc-1', generation: 1 }
    let version = 1
    const api = {
      dispatch: async (command: BridgeCommand) => {
        calls.push(command)
        version += 1
        return replyFor(command, state({
          document,
          state_version: version,
          acknowledged_seq: (command as { edit_seq: number }).edit_seq,
        }))
      },
      poll: async () => ({
        state_version: version,
        state: state({ document, state_version: version }),
      }),
    }
    const client = createClient(api)

    await client.pollOnce()
    await client.sendEdit(FIELD, '1')
    document = { document_id: 'doc-2', generation: 1 }
    version = 5
    await client.pollOnce()
    await client.sendEdit(FIELD, '2')

    const currentPoll = api.poll
    const staleDocument = { document_id: 'doc-1', generation: 1 }
    api.poll = async () => ({
      state_version: 2,
      state: state({ document: staleDocument, state_version: 2 }),
    })
    await client.pollOnce()
    api.poll = currentPoll

    await client.sendEdit(FIELD, '3')

    const sequences = calls
      .filter((call) => call.type === 'edit')
      .map((call) => (call as { edit_seq: number }).edit_seq)
    expect(sequences).toEqual([1, 1, 2])
  })

  it('编辑被拒后下一笔仍使用后端已确认序号', async () => {
    const calls: BridgeCommand[] = []
    let acknowledged = 0
    let version = 1
    const api = {
      dispatch: async (command: BridgeCommand) => {
        calls.push(command)
        const edit = command as { edit_seq: number; raw: string }
        if (edit.edit_seq !== acknowledged + 1) {
          version += 1
          return {
            request_id: command.request_id,
            status: 'error',
            code: 'out_of_order',
            state: state({
              acknowledged_seq: acknowledged,
              state_version: version,
            }),
          }
        }
        if (edit.raw === '2') {
          version += 1
          return {
            request_id: command.request_id,
            status: 'error',
            code: 'locked',
            state: state({
              acknowledged_seq: acknowledged,
              state_version: version,
            }),
          }
        }
        acknowledged = edit.edit_seq
        version += 1
        return replyFor(command, state({
          acknowledged_seq: acknowledged,
          state_version: version,
          dirty: true,
          save_status: 'dirty',
        }))
      },
      poll: async () => ({
        state_version: version,
        state: state({
          acknowledged_seq: acknowledged,
          state_version: version,
        }),
      }),
    }
    const client = createClient(api)

    await client.pollOnce()
    await client.sendEdit(FIELD, '1')
    const rejected = await client.sendEdit(FIELD, '2')
    await client.sendEdit(FIELD, '3')

    expect(rejected.status).toBe('error')
    expect(rejected.code).toBe('locked')
    const sequences = calls.map(
      (call) => (call as { edit_seq: number }).edit_seq)
    expect(sequences).toEqual([1, 2, 2])
  })

  it('同文档更旧回复不会让编辑序号回退', async () => {
    const calls: BridgeCommand[] = []
    let version = 1
    const api = {
      dispatch: async (command: BridgeCommand) => {
        calls.push(command)
        const edit = command as { edit_seq: number }
        version += 1
        return replyFor(command, state({
          acknowledged_seq: edit.edit_seq === 2 ? 0 : edit.edit_seq,
          state_version: version,
        }))
      },
      poll: async () => ({ state_version: version, state: state() }),
    }
    const client = createClient(api)

    await client.pollOnce()
    await client.sendEdit(FIELD, '1')
    await client.sendEdit(FIELD, '2')
    await client.sendEdit(FIELD, '3')

    const sequences = calls.map(
      (call) => (call as { edit_seq: number }).edit_seq)
    expect(sequences).toEqual([1, 2, 2])
  })

  it('文档身份校验拒绝小数代次与空 ID', () => {
    expect(isDocumentKey({ document_id: 'doc', generation: 1.5 })).toBe(false)
    expect(isDocumentKey({ document_id: '', generation: 1 })).toBe(false)
    expect(isDocumentKey({ document_id: 'doc', generation: 1 })).toBe(true)
  })
})
