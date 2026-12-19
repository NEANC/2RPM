import { expect, it, vi } from 'vitest'

import { bridgeApi } from '../src/bridge/client'

/** 普通网页上出现的旧宿主对象不能成为应用桥接。 */
it('仅连接 Tauri 提供的受限命令', () => {
  const legacy = { pywebview: { api: { dispatch: vi.fn(), poll: vi.fn() } } }
  expect(bridgeApi({ ...legacy, __TAURI_INTERNALS__: undefined })).toBeNull()
})

/** 仅有 WRY 注入时也要立即取得桥接，参数必须与 Rust 命令一致。 */
it('在 Tauri 中通过受限命令取得状态并发送编辑', async () => {
  const invoke = vi.fn().mockResolvedValue({ state_version: 7, state: null })
  const api = bridgeApi({ __TAURI_INTERNALS__: { invoke } })
  expect(api).not.toBeNull()
  await expect(api!.poll(7)).resolves.toEqual({ state_version: 7, state: null })
  expect(invoke).toHaveBeenCalledWith('poll', { afterVersion: 7 })
  const command = {
    type: 'edit', request_id: 'e1', document: { document_id: 'doc', generation: 1 },
    field: { path: ['monitor', 'target'], item_id: null }, edit_seq: 1, raw: 'notepad.exe',
  } as const
  await api!.dispatch({ ...command, field: { ...command.field, path: [...command.field.path] } })
  expect(invoke).toHaveBeenCalledWith('dispatch', { command })
})
