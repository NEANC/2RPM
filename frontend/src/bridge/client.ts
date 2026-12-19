import { computed, ref, watch, type ComputedRef, type Ref } from 'vue'

import { isDocumentKey } from './contracts'
import type {
  ActionName,
  ActionPayload,
  BridgeCommand,
  ConfirmPayload,
  DocumentKey,
  EditPayload,
  FieldRef,
  InputValue,
  PollResult,
  Reply,
  StateView,
  TransactionView,
} from './contracts'

export const COMPOSING_MESSAGE = '请先完成输入'
export const BRIDGE_MISSING_MESSAGE = '无法连接本地桥接（等待超时），界面功能不可用。请重新启动 2RPM 配置。'
export const BRIDGE_READY_TIMEOUT_MS = 5000

type ImageChoiceContext = Pick<ConfirmPayload, 'transaction_id' | 'document' | 'revision'>

interface BridgeApi {
  dispatch(command: BridgeCommand): Promise<unknown>
  poll(afterVersion: number): Promise<unknown>
  preview?(previewId: string): Promise<unknown>
  chooseImage?(context: ImageChoiceContext): Promise<unknown>
  choose_image?(context: ImageChoiceContext): Promise<unknown>
}

export interface CommittableDraft {
  commit(): Promise<void>
}

export interface BridgeTarget {
  __TAURI_INTERNALS__?: {
    invoke(name: string, args: Record<string, unknown>): Promise<unknown>
  }
  addEventListener?(type: string, listener: () => void): void
  removeEventListener?(type: string, listener: () => void): void
  pywebview?: { api?: BridgeApi }
}

declare global {
  interface Window {
    pywebview?: { api?: BridgeApi }
  }
}

export class BridgeError extends Error {
  readonly code: string

  constructor(code: string, message = code) {
    super(message)
    this.name = 'BridgeError'
    this.code = code
  }
}

export interface BridgeClient {
  readonly state: Ref<StateView | null>
  readonly composing: Ref<boolean>
  readonly hasPendingInput: ComputedRef<boolean>
  sendEdit(field: FieldRef, raw: InputValue): Promise<Reply>
  runAction(name: ActionName, payload?: Record<string, unknown>): Promise<Reply>
  confirm(transaction: TransactionView, choice: string): Promise<Reply>
  preview(previewId: string): Promise<string | null>
  chooseImage(): Promise<string | null>
  commitAndRun(
    name: ActionName,
    payload?: Record<string, unknown>,
    drafts?: readonly CommittableDraft[],
  ): Promise<Reply>
  pollOnce(): Promise<StateView | null>
  startPolling(intervalMs?: number): void
  stopPolling(): void
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value)
}

function isStateView(value: unknown): value is StateView {
  if (!isRecord(value)) {
    return false
  }
  return isDocumentKey(value.document)
    && isInteger(value.revision)
    && isInteger(value.acknowledged_seq)
    && isInteger(value.state_version)
    && isRecord(value.raw)
    && isRecord(value.rows)
    && isRecord(value.items)
    && Array.isArray(value.sensitive)
    && typeof value.dirty === 'boolean'
    && typeof value.save_status === 'string'
    && (value.conflict === null || isRecord(value.conflict))
    && Array.isArray(value.diagnostics)
    && (value.transaction === null || isRecord(value.transaction))
    && (value.test === null || isRecord(value.test))
    && (value.path === null || typeof value.path === 'string')
    && isRecord(value.page_data)
    && (value.launch === null || isRecord(value.launch))
    && (value.update === null || value.update === undefined
      || isRecord(value.update))
}

function parseReply(value: unknown): Reply {
  if (!isRecord(value)
      || typeof value.request_id !== 'string'
      || typeof value.status !== 'string'
      || typeof value.code !== 'string'
      || !isStateView(value.state)) {
    throw new BridgeError('invalid_response', '桥接返回了无法识别的响应')
  }
  return value as unknown as Reply
}

function parsePoll(value: unknown): PollResult | null {
  if (!isRecord(value) || !isInteger(value.state_version)) {
    return null
  }
  if (value.state !== null && !isStateView(value.state)) {
    return null
  }
  return value as unknown as PollResult
}

function newRequestId(scope: string): string {
  return `${scope}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

export function createClient(api: BridgeApi): BridgeClient {
  const state = ref<StateView | null>(null)
  const composing = ref(false)
  const pendingEdits = ref(0)
  const rejectedFields = ref(new Set<string>())
  const hasPendingInput = computed(
    () => pendingEdits.value > 0 || composing.value || rejectedFields.value.size > 0)
  const rejectedEdit = new BridgeError('edit_rejected', '输入未被后端接受，请重试。')

  let editSeq = 0
  let editDocument: DocumentKey | null = null
  let queue: Promise<unknown> = Promise.resolve()
  let timer: ReturnType<typeof setInterval> | null = null
  let pollInFlight = false
  let saving: Promise<Reply> | null = null
  let inputGeneration = 0

  watch(composing, () => { inputGeneration += 1 }, { flush: 'sync' })

  function checkActionInput(name: ActionName, generation: number): void {
    if (generation !== inputGeneration
        && ['prepare_test', 'select_test', 'retry_test', 'launch_cli', 'new', 'open', 'close'].includes(name)) {
      throw new BridgeError('input_changed', '输入已变化，请重新发起操作。')
    }
  }

  function enqueue<T>(job: () => Promise<T>): Promise<T> {
    const run = queue.then(job, job)
    queue = run.then(() => undefined, () => undefined)
    return run
  }

  function sameDocument(left: DocumentKey, right: DocumentKey): boolean {
    return left.document_id === right.document_id
      && left.generation === right.generation
  }

  function nextEditSeq(document: DocumentKey): number {
    if (editDocument === null || !sameDocument(editDocument, document)) {
      // 新身份在首次快照时同步序号，重连后接续已确认的编辑。
      editDocument = document
      editSeq = 0
    }
    return editSeq + 1
  }

  function applyEditReply(snapshot: StateView): void {
    if (editDocument !== null && sameDocument(editDocument, snapshot.document)) {
      // 同文档只前进不回退，避免更旧回复让下一笔序号重复。
      editSeq = Math.max(editSeq, snapshot.acknowledged_seq)
      return
    }
    editDocument = snapshot.document
    editSeq = snapshot.acknowledged_seq
  }

  function applyState(next: StateView): void {
    const current = state.value
    if (current !== null && next.state_version <= current.state_version) {
      return
    }
    if (current !== null && !sameDocument(current.document, next.document)) {
      rejectedFields.value.clear()
    }
    applyEditReply(next)
    state.value = next
  }

  function currentDocument(): DocumentKey {
    if (state.value === null) {
      throw new BridgeError('not_ready', '桥接尚未返回初始状态')
    }
    return state.value.document
  }

  function sendEdit(field: FieldRef, raw: InputValue): Promise<Reply> {
    if (composing.value) {
      return Promise.reject(new BridgeError('composing', COMPOSING_MESSAGE))
    }
    if (state.value === null) {
      return Promise.reject(
        new BridgeError('not_ready', '桥接尚未返回初始状态'))
    }
    const document = currentDocument()
    inputGeneration += 1
    pendingEdits.value += 1
    const job = enqueue(async () => {
      if (!sameDocument(document, currentDocument())) {
        throw new BridgeError('stale_document', '输入所属配置已切换，请重新输入。')
      }
      const command: EditPayload = {
        type: 'edit',
        request_id: newRequestId('edit'),
        document,
        edit_seq: nextEditSeq(document),
        field,
        raw,
      }
      const key = JSON.stringify([field.path, field.item_id])
      try {
        const reply = parseReply(await api.dispatch(command))
        applyState(reply.state)
        if (sameDocument(document, currentDocument())) {
          if (reply.status === 'ok') {
            rejectedFields.value.delete(key)
          } else {
            rejectedFields.value.add(key)
          }
        }
        return reply
      } catch (cause) {
        if (sameDocument(document, currentDocument())) {
          rejectedFields.value.add(key)
        }
        throw cause
      }
    })
    return job.finally(() => {
      pendingEdits.value = Math.max(0, pendingEdits.value - 1)
    })
  }

  function runAction(
    name: ActionName,
    payload: Record<string, unknown> = {},
  ): Promise<Reply> {
    if (composing.value) {
      return Promise.reject(new BridgeError('composing', COMPOSING_MESSAGE))
    }
    if (name === 'save' && saving !== null) {
      return saving
    }
    const generation = inputGeneration
    const job = enqueue(async () => {
      checkActionInput(name, generation)
      if (composing.value) {
        throw new BridgeError('composing', COMPOSING_MESSAGE)
      }
      if (rejectedFields.value.size > 0 && !['cancel_transaction', 'open', 'new', 'close'].includes(name)) {
        throw rejectedEdit
      }
      const current = state.value
      if (current === null) {
        throw new BridgeError('not_ready', '桥接尚未返回初始状态')
      }
      const command: ActionPayload = {
        type: 'action',
        request_id: newRequestId('action'),
        document: current.document,
        acknowledged_seq: current.acknowledged_seq,
        name,
        payload,
      }
      const reply = parseReply(await api.dispatch(command))
      applyState(reply.state)
      return reply
    })
    if (name !== 'save') {
      return job
    }
    // 快捷键和按钮共用正在派发的请求，避免排队补存或重复打开选择器。
    saving = job.finally(() => { saving = null })
    return saving
  }

  async function commitAndRun(
    name: ActionName,
    payload: Record<string, unknown> = {},
    drafts: readonly CommittableDraft[] = [],
  ): Promise<Reply> {
    if (composing.value) {
      throw new BridgeError('composing', COMPOSING_MESSAGE)
    }
    const generation = inputGeneration
    for (const draft of drafts) {
      await draft.commit()
      checkActionInput(name, generation)
    }
    return runAction(name, payload)
  }

  function confirm(
    transaction: TransactionView,
    choice: string,
  ): Promise<Reply> {
    return enqueue(async () => {
      if (rejectedFields.value.size > 0 && ['save', 'save_as', 'overwrite', 'confirm'].includes(choice)) {
        throw rejectedEdit
      }
      const command: ConfirmPayload = {
        type: 'confirm',
        request_id: newRequestId('confirm'),
        transaction_id: transaction.id,
        document: transaction.document,
        revision: transaction.revision,
        choice,
      }
      const reply = parseReply(await api.dispatch(command))
      applyState(reply.state)
      return reply
    })
  }

  async function preview(previewId: string): Promise<string | null> {
    const method = api.preview
    if (typeof method !== 'function') {
      return null
    }
    try {
      const value = await method.call(api, previewId)
      return typeof value === 'string' && value !== '' ? value : null
    } catch {
      return null
    }
  }

  async function chooseImage(): Promise<string | null> {
    const method = api.choose_image ?? api.chooseImage
    const test = state.value?.test
    if (typeof method !== 'function' || test?.kind !== 'upload'
        || test.phase !== 'awaiting_parameters'
        || typeof test.transaction_id !== 'string' || !test.transaction_id
        || typeof test.revision !== 'number' || !isDocumentKey(test.document)) {
      return null
    }
    const context = {
      transaction_id: test.transaction_id,
      document: { ...test.document },
      revision: test.revision,
    }
    try {
      const value = await method.call(api, context)
      const current = state.value?.test
      if (current?.transaction_id !== context.transaction_id
          || current.phase !== 'awaiting_parameters'
          || current.revision !== context.revision
          || !isDocumentKey(current.document)
          || current.document.document_id !== context.document.document_id
          || current.document.generation !== context.document.generation) {
        return null
      }
      return typeof value === 'string' && value !== '' ? value : null
    } catch {
      return null
    }
  }

  async function pollOnce(): Promise<StateView | null> {
    if (pollInFlight) {
      return null
    }
    pollInFlight = true
    try {
      const afterVersion = state.value?.state_version ?? 0
      const result = parsePoll(await api.poll(afterVersion))
      if (result === null) {
        return null
      }
      if (result.state !== null) {
        applyState(result.state)
      }
      return result.state
    } catch {
      return null
    } finally {
      pollInFlight = false
    }
  }

  function startPolling(intervalMs = 200): void {
    if (timer !== null) {
      return
    }
    timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) {
        return
      }
      void pollOnce()
    }, intervalMs)
  }

  function stopPolling(): void {
    if (timer === null) {
      return
    }
    clearInterval(timer)
    timer = null
  }

  return {
    state,
    composing,
    hasPendingInput,
    sendEdit,
    runAction,
    commitAndRun,
    confirm,
    preview,
    chooseImage,
    pollOnce,
    startPolling,
    stopPolling,
  }
}

/** 两个宿主共用相同的文档、动作和轮询契约。 */
export function bridgeApi(target: BridgeTarget): BridgeApi | null {
  const tauri = target.__TAURI_INTERNALS__
  if (typeof tauri?.invoke === 'function') {
    return {
      dispatch: command => tauri.invoke('dispatch', { command }),
      poll: afterVersion => tauri.invoke('poll', { afterVersion }),
      preview: previewId => tauri.invoke('preview', { previewId }),
      chooseImage: context => tauri.invoke('choose_image', { context }),
    }
  }
  const candidate = target.pywebview?.api
  if (candidate === undefined) {
    return null
  }
  if (typeof candidate.dispatch !== 'function'
      || typeof candidate.poll !== 'function') {
    return null
  }
  return candidate
}

export function waitForBridge(
  target: BridgeTarget | undefined = globalThis.window as unknown as BridgeTarget,
  timeoutMs = BRIDGE_READY_TIMEOUT_MS,
): Promise<BridgeApi | null> {
  if (target === undefined) {
    return Promise.resolve(null)
  }
  const existing = bridgeApi(target)
  if (existing !== null) {
    return Promise.resolve(existing)
  }
  const addListener = target.addEventListener?.bind(target)
  const removeListener = target.removeEventListener?.bind(target)
  if (addListener === undefined) {
    return Promise.resolve(null)
  }
  return new Promise((resolve) => {
    let settled = false
    const finish = (api: BridgeApi | null) => {
      if (settled) {
        return
      }
      settled = true
      clearTimeout(timer)
      removeListener?.('pywebviewready', onReady)
      resolve(api)
    }
    const onReady = () => finish(bridgeApi(target))
    const timer = setTimeout(() => finish(bridgeApi(target)), timeoutMs)
    addListener('pywebviewready', onReady)
  })
}
