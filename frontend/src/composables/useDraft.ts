import { ref, watch, type Ref } from 'vue'

import {
  BridgeError,
  COMPOSING_MESSAGE,
  type BridgeClient,
} from '../bridge/client'
import type { FieldRef, InputValue, RawValue } from '../bridge/contracts'

export interface Draft {
  readonly value: Ref<RawValue>
  readonly error: Ref<string | null>
  setInput(raw: string | boolean): void
  beginComposition(): void
  endComposition(raw: string): void
  commit(): Promise<void>
}

export function fieldKey(field: FieldRef): string {
  if (field.item_id !== null) {
    const listPath = field.path.slice(0, -1).join('.')
    return `${listPath}[${field.item_id}].${field.path[field.path.length - 1]}`
  }
  return field.path.join('.')
}

function messageOf(cause: unknown): string {
  if (cause instanceof BridgeError) {
    return cause.message
  }
  return '输入未能提交，请稍后重试。'
}

export function useDraft(field: FieldRef, client: BridgeClient): Draft {
  const value = ref<RawValue>(null)
  const error = ref<string | null>(null)
  const key = fieldKey(field)

  let localVersion = 0
  let ackedVersion = 0
  let pending: Promise<void> | null = null
  let lastSent: InputValue | null = null
  let lastAcked: InputValue | null = null
  let document = client.state.value?.document ?? null

  watch(() => client.state.value, (next) => {
    if (next === null || !(key in next.raw)) {
      return
    }
    if (document !== null && (document.document_id !== next.document.document_id
        || document.generation !== next.document.generation)) {
      error.value = null
      localVersion = 0
      ackedVersion = 0
      lastSent = null
      lastAcked = null
      pending = null
    }
    document = next.document
    // 本地输入版本高于已确认版本时不替换控件值，避免晚到响应覆盖。
    if (localVersion > ackedVersion) {
      return
    }
    const presented = next.raw[key]
    if (value.value !== presented) {
      lastSent = null
      lastAcked = null
      value.value = presented
    }
  }, { immediate: true })

  function send(raw: InputValue): Promise<void> {
    const version = ++localVersion
    const sentDocument = document
    const isStale = () => sentDocument !== null && document !== null
      && (sentDocument.document_id !== document.document_id
        || sentDocument.generation !== document.generation)
    lastSent = raw
    const job = client.sendEdit(field, raw).then(
      (reply) => {
        if (isStale()) {
          throw new BridgeError('stale_document', '输入所属配置已切换，请重新输入。')
        }
        if (client.state.value === null
            || client.state.value.document.document_id !== reply.state.document.document_id
            || client.state.value.document.generation !== reply.state.document.generation) {
          throw new BridgeError('stale_document', '输入所属配置已切换，请重新输入。')
        }
        if (reply.status === 'ok') {
          ackedVersion = Math.max(ackedVersion, version)
          lastAcked = raw
          if (localVersion === version) error.value = null
          // 回复应用早于本回调，watcher 可能已按旧确认版本跳过；这里直接回填。
          if (localVersion === version && key in reply.state.raw) {
            const presented = reply.state.raw[key]
            if (value.value !== presented) {
              value.value = presented
            }
          }
          return
        }
        lastSent = null
        // 被拒也是一次已处理结果；放行后续重载值回填控件。
        ackedVersion = Math.max(ackedVersion, version)
        error.value = '输入未被后端接受，请重试。'
        throw new BridgeError(reply.code, error.value)
      },
      (cause) => {
        if (isStale()) {
          throw new BridgeError('stale_document', '输入所属配置已切换，请重新输入。')
        }
        ackedVersion = Math.max(ackedVersion, version)
        lastSent = null
        error.value = messageOf(cause)
        throw cause
      },
    )
    job.catch(() => {})
    pending = job
    return job
  }

  function setInput(raw: string | boolean): void {
    value.value = raw
    error.value = null
    if (client.composing.value) {
      localVersion += 1
      return
    }
    if (lastSent === raw && lastAcked === raw) {
      ackedVersion = localVersion
      return
    }
    void send(raw).catch((cause) => {
      if (cause instanceof BridgeError && cause.code === 'stale_document') {
        return
      }
      error.value = messageOf(cause)
    })
  }

  function beginComposition(): void {
    client.composing.value = true
  }

  function endComposition(raw: string): void {
    client.composing.value = false
    setInput(raw)
  }

  async function commit(): Promise<void> {
    if (client.composing.value) {
      throw new BridgeError('composing', COMPOSING_MESSAGE)
    }
    // 每次输入都会立即入队；这里只等待已提交的原文获得后端确认。
    if (pending !== null) {
      await pending
    }
  }

  return {
    value,
    error,
    setInput,
    beginComposition,
    endComposition,
    commit,
  }
}
