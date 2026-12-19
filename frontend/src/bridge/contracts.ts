export const PROTOCOL_VERSION = 1

export type ActionName =
  | 'save'
  | 'save_as'
  | 'new'
  | 'open'
  | 'close'
  | 'validate'
  | 'preview'
  | 'set_preferences'
  | 'list_add'
  | 'list_delete'
  | 'list_move'
  | 'monitor_target_kind'
  | 'select_path'
  | 'list_windows'
  | 'prepare_test'
  | 'select_test'
  | 'confirm'
  | 'cancel_transaction'
  | 'cancel_test'
  | 'show_result'
  | 'hide_result'
  | 'retry_test'
  | 'retry_recovery'
  | 'launch_cli'
  | 'open_log_dir'
  | 'open_external'
  | 'check_updates'
  | 'prepare_update'
  | 'confirm_update'
  | 'cancel_update'

export const ACTION_NAMES: readonly ActionName[] = [
  'cancel_test',
  'cancel_transaction',
  'cancel_update',
  'check_updates',
  'close',
  'confirm',
  'confirm_update',
  'hide_result',
  'launch_cli',
  'list_add',
  'list_delete',
  'list_move',
  'list_windows',
  'monitor_target_kind',
  'new',
  'open',
  'open_external',
  'open_log_dir',
  'prepare_test',
  'prepare_update',
  'preview',
  'retry_recovery',
  'retry_test',
  'save',
  'save_as',
  'select_path',
  'select_test',
  'set_preferences',
  'show_result',
  'validate',
]

export interface DocumentKey {
  document_id: string
  generation: number
}

export function isDocumentKey(value: unknown): value is DocumentKey {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return false
  }
  const candidate = value as Record<string, unknown>
  return typeof candidate.document_id === 'string'
    && candidate.document_id !== ''
    && Number.isInteger(candidate.generation)
}

export interface FieldRef {
  path: string[]
  item_id: string | null
}

export type InputValue = string | boolean
export type RawValue = string | boolean | null

export interface EditCommand {
  request_id: string
  document: DocumentKey
  edit_seq: number
  field: FieldRef
  raw: string | boolean
}

export interface ActionCommand {
  request_id: string
  document: DocumentKey
  acknowledged_seq: number
  name: ActionName
  payload: Record<string, unknown>
}

export interface ConfirmCommand {
  request_id: string
  transaction_id: string
  document: DocumentKey
  revision: number
  choice: string
}

export type EditPayload = EditCommand & { type: 'edit' }
export type ActionPayload = ActionCommand & { type: 'action' }
export type ConfirmPayload = ConfirmCommand & { type: 'confirm' }
export type BridgeCommand = EditPayload | ActionPayload | ConfirmPayload

export type TestKind = 'capture' | 'upload' | 'notify'

export interface TestChannelResult {
  provider: string
  status: string
  reason: string
}

export interface TestResultView {
  kind: TestKind
  request_id: string
  document: DocumentKey
  revision: number
  status: string
  problem: string
  solution: string
  preview_id: string | null
  upload_url: string | null
  channels: TestChannelResult[]
}

export interface TestView {
  active: boolean
  stage: string
  kind: TestKind | null
  document: DocumentKey | null
  revision: number
  transaction_id: string | null
  path?: string | null
  phase: string | null
  options: string[]
  request_id: string | null
  result: TestResultView | null
  visible: boolean
}

export interface LaunchChange {
  path: string
  operation: string
  before: string
  after: string
}

export interface LaunchView {
  phase: string
  transaction_id: string
  document: DocumentKey
  revision: number
  options: string[]
  changes: LaunchChange[]
}

export interface StateView {
  document: DocumentKey
  revision: number
  acknowledged_seq: number
  state_version: number
  raw: Record<string, RawValue>
  rows: Record<string, string[]>
  items: Record<string, Record<string, Record<string, RawValue>>>
  sensitive: string[]
  dirty: boolean
  save_status: string
  conflict: Record<string, unknown> | null
  diagnostics: Record<string, unknown>[]
  transaction: Record<string, unknown> | null
  test: Record<string, unknown> | null
  path: string | null
  page_data: Record<string, unknown>
  launch: Record<string, unknown> | null
  update?: Record<string, unknown> | null
}

export interface Reply {
  request_id: string
  status: string
  code: string
  state: StateView
}

export interface PollResult {
  state_version: number
  state: StateView | null
}

export const LAUNCH_MESSAGES: Record<string, string> = {
  launched: '已创建 CLI 进程',
  launch_failed: '无法创建 CLI 进程',
  cli_not_found: '未找到匹配的 CLI 程序',
  identity_unavailable: '无法确认 CLI 的组件身份，请使用同一发行系列的 Rust 版程序',
  validation_failed: '配置存在错误，请先修正后再启动',
  no_document: '请先保存配置后再启动 CLI',
  launch_stale: '配置已变化，请重新启动',
  failed: '保存配置失败，已取消启动',
  managed_directory: '请先将配置另存到 current 目录之外',
  launch_cancelled: '',
}

/**
 * 返回启动 CLI 结果码对应的提示文案。
 *
 * Args:
 *   code: 回复中的稳定结果码。
 *
 * Returns:
 *   str: 安全中文提示；未知结果码返回空字符串。
 */
export function launchMessage(code: string): string {
  return LAUNCH_MESSAGES[code] ?? ''
}

export interface TransactionView {
  id: string
  kind: string
  document: DocumentKey
  revision: number
  phase: string
  choice: string | null
  expected_fingerprint: string | null
  options: string[]
  path: string | null
}
