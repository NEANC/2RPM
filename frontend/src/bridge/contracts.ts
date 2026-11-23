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
  | 'launch_cli'
  | 'open_log_dir'
  | 'open_external'

export const ACTION_NAMES: readonly ActionName[] = [
  'cancel_test',
  'cancel_transaction',
  'close',
  'confirm',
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
  'preview',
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
