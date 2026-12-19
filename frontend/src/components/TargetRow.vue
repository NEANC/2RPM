<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import type { FieldRef } from '../bridge/contracts'
import { fieldKey, useDraft, type Draft } from '../composables/useDraft'

const props = defineProps<{
  client: BridgeClient
  itemId: string
  provider: string
  target: string
}>()

const PROVIDERS = [
  { value: 'window', label: '窗口' },
  { value: 'adb', label: 'ADB' },
]

const ADB_TARGET = /^(.+):(\d+)$/
const PORT_MIN = 0
const PORT_MAX = 65535

const providerField: FieldRef = {
  path: ['push', 'screenshot', 'targets', 'provider'],
  item_id: props.itemId,
}
const targetField: FieldRef = {
  path: ['push', 'screenshot', 'targets', 'target'],
  item_id: props.itemId,
}

const providerDraft = useDraft(providerField, props.client)
const targetDraft = useDraft(targetField, props.client)

const providerKey = fieldKey(providerField)
const targetKey = fieldKey(targetField)

const pickerOpen = ref(false)
const pickerBusy = ref(false)
const pickerMessage = ref('')
const incompletePort = ref<string | null>(null)
const documentIdentity = computed(() => {
  const document = props.client.state.value?.document
  return document === undefined ? ''
    : `${document.document_id}:${document.generation}`
})

function textOf(draft: Draft): string {
  const value = draft.value.value
  return typeof value === 'string' ? value : ''
}

const providerValue = computed(() => {
  const value = textOf(providerDraft)
  return value === '' ? props.provider : value
})
const targetText = computed(() => {
  if (targetDraft.value.value === null) {
    return props.target
  }
  return textOf(targetDraft)
})
const isAdb = computed(() => providerValue.value === 'adb')
const draftError = computed(
  () => providerDraft.error.value ?? targetDraft.error.value)

interface AdbParts {
  address: string
  port: string
}

function parseAdb(text: string): AdbParts | null {
  const matched = ADB_TARGET.exec(text)
  if (matched === null) {
    return null
  }
  return { address: matched[1], port: matched[2] }
}

const adb = computed(() => parseAdb(targetText.value))
const addressText = computed(
  () => (adb.value === null ? targetText.value : adb.value.address))
const portText = computed(
  () => (incompletePort.value ?? (adb.value === null ? '' : adb.value.port)))

watch([documentIdentity, () => props.target, targetText], () => {
  incompletePort.value = null
})

const windows = computed<string[]>(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  const list = pageData.windows
  if (!Array.isArray(list)) {
    return []
  }
  return list.filter((item): item is string => typeof item === 'string')
})

const windowChoices = computed<string[]>(() => {
  const query = targetText.value.trim().toLowerCase()
  if (query === '') {
    return windows.value
  }
  return windows.value.filter(
    (title) => title.toLowerCase().includes(query))
})

function onProviderChange(event: Event): void {
  providerDraft.setInput((event.target as HTMLSelectElement).value)
}

function onWindowInput(event: Event): void {
  targetDraft.setInput((event.target as HTMLInputElement).value)
}

function onWindowCompositionEnd(event: CompositionEvent): void {
  targetDraft.endComposition((event.target as HTMLInputElement).value)
}

/** 粘贴完整地址时按整体写入，单独修改地址时保留原端口。 */
function addressValue(event: Event): string {
  const value = (event.target as HTMLInputElement).value
  const parts = adb.value
  return parts === null || ADB_TARGET.test(value) ? value : value + ':' + parts.port
}

/** 普通输入与组合结束共用地址拼接规则。 */
function onAddressInput(event: Event): void {
  targetDraft.setInput(addressValue(event))
}

/** 结束全局输入法状态后提交完整目标。 */
function onAddressCompositionEnd(event: CompositionEvent): void {
  targetDraft.endComposition(addressValue(event))
}

function onPortInput(event: Event): void {
  const input = event.target as HTMLInputElement
  const value = input.value
  const parts = adb.value
  if (parts === null) {
    input.value = portText.value
    return
  }
  if (value === '') {
    incompletePort.value = value
    return
  }
  if (!/^\d+$/.test(value)) {
    input.value = portText.value
    return
  }
  const port = Number(value)
  if (!Number.isFinite(port) || port < PORT_MIN || port > PORT_MAX) {
    input.value = portText.value
    return
  }
  incompletePort.value = null
  targetDraft.setInput(`${parts.address}:${value}`)
}

function stepPort(delta: number): void {
  incompletePort.value = null
  const parts = adb.value
  if (parts === null) {
    return
  }
  const current = Number(parts.port)
  if (!Number.isFinite(current)) {
    return
  }
  const next = Math.min(PORT_MAX, Math.max(PORT_MIN, current + delta))
  if (next === current) {
    return
  }
  targetDraft.setInput(`${parts.address}:${next}`)
}

async function openWindowPicker(): Promise<void> {
  pickerOpen.value = true
  pickerBusy.value = true
  pickerMessage.value = ''
  try {
    const reply = await props.client.runAction('list_windows')
    if (reply.status !== 'ok') {
      pickerMessage.value = '无法枚举窗口，可继续手动输入'
    }
  } catch (cause) {
    pickerMessage.value = cause instanceof BridgeError
      ? cause.message
      : '无法枚举窗口，可继续手动输入'
  } finally {
    pickerBusy.value = false
  }
}

function chooseWindow(title: string): void {
  targetDraft.setInput(title)
  pickerOpen.value = false
}

function clearTarget(): void {
  targetDraft.setInput('')
  pickerOpen.value = false
}
</script>

<template>
  <div class="target-row">
    <label class="field field-inline">
      <span class="field-label">类型</span>
      <select
        class="control"
        :data-field="providerKey"
        :value="providerValue"
        @change="onProviderChange"
      >
        <option
          v-for="entry in PROVIDERS"
          :key="entry.value"
          :value="entry.value"
        >
          {{ entry.label }}
        </option>
      </select>
    </label>

    <template v-if="isAdb">
      <label class="field">
        <span class="field-label">设备地址</span>
        <input
          class="control"
          type="text"
          :data-field="targetKey"
          :value="addressText"
          placeholder="序列号或地址"
          @input="onAddressInput"
          @compositionstart="targetDraft.beginComposition"
          @compositionend="onAddressCompositionEnd"
        />
      </label>
      <div class="field">
        <span class="field-label">端口</span>
        <div class="stepper">
          <input
            class="control stepper-input"
            type="text"
            inputmode="numeric"
            data-target-port
            :value="portText"
            :disabled="adb === null"
            aria-label="端口"
            @input="onPortInput"
            @blur="incompletePort = null"
          />
          <div class="stepper-arrows">
            <button
              class="icon-button"
              type="button"
              data-port-step="up"
              title="端口加一"
              aria-label="端口加一"
              :disabled="adb === null"
              @click="stepPort(1)"
            >
              ▲
            </button>
            <button
              class="icon-button"
              type="button"
              data-port-step="down"
              title="端口减一"
              aria-label="端口减一"
              :disabled="adb === null"
              @click="stepPort(-1)"
            >
              ▼
            </button>
          </div>
        </div>
      </div>
      <p v-if="incompletePort !== null" class="field-hint">请输入端口，离开输入框将恢复原值。</p>
      <p v-if="adb === null" class="field-hint">
        当前目标无法拆分端口，编辑地址时将原样保存。
      </p>
    </template>

    <template v-else>
      <div class="field window-field">
        <span class="field-label">窗口标题</span>
        <div class="path-input">
          <input
            class="control"
            type="text"
            :data-field="targetKey"
            :value="targetText"
            aria-label="窗口标题"
            placeholder="窗口标题，可搜索"
            @input="onWindowInput"
            @compositionstart="targetDraft.beginComposition"
            @compositionend="onWindowCompositionEnd"
          />
          <button
            class="path-action"
            type="button"
            data-action="list_windows"
            title="列举窗口"
            aria-label="列举窗口"
            @click="openWindowPicker"
          >
            ⌕
          </button>
          <button
            class="path-action"
            type="button"
            data-action="clear_target"
            title="清除"
            aria-label="清除窗口标题"
            @click="clearTarget"
          >
            ×
          </button>
        </div>
      </div>
      <div v-if="pickerOpen" class="field window-picker">
        <p v-if="pickerBusy" class="field-hint">正在读取窗口列表…</p>
        <template v-else>
          <p v-if="windows.length === 0" class="field-hint">
            未找到可用窗口，可继续手动输入。
          </p>
          <p v-else-if="windowChoices.length === 0" class="field-hint">
            没有匹配的窗口标题，可继续手动输入。
          </p>
          <div v-else class="window-dropdown">
            <button
              v-for="title in windowChoices"
              :key="title"
              class="window-option"
              type="button"
              @click="chooseWindow(title)"
            >
              {{ title }}
            </button>
          </div>
          <p v-if="pickerMessage" class="field-hint">{{ pickerMessage }}</p>
          <div class="window-footer">
            <button
              class="link-button"
              type="button"
              data-action="cancel_window"
              @click="pickerOpen = false"
            >
              取消
            </button>
          </div>
        </template>
      </div>
    </template>

    <p v-if="draftError" class="field-hint">{{ draftError }}</p>
  </div>
</template>
