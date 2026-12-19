<script setup lang="ts">
import ModalDialog from '../components/ModalDialog.vue'
import {
  computed,
  onBeforeUnmount,
  ref,
  type ComponentPublicInstance,
} from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import type { ActionName, RawValue } from '../bridge/contracts'
import ChannelRow from '../components/ChannelRow.vue'
import EventRow from '../components/EventRow.vue'
import RawInput from '../components/RawInput.vue'
import ReorderList from '../components/ReorderList.vue'
import { useFieldFocus } from '../composables/useFieldFocus'
import { useDraft, type Draft } from '../composables/useDraft'
import { pageModalOpen } from '../shell'
import { openTest, testNotice } from '../test-flow'

interface CatalogField {
  name: string
  required: boolean
  secret: boolean
  label: string
}

interface CatalogEntry {
  provider: string
  label: string
  fields: CatalogField[]
}

interface VariableOption {
  name: string
  label: string
}

const props = defineProps<{
  client: BridgeClient
}>()

const CHANNEL_KEY = 'push.push_channel_settings.channels'
const FAIL_MESSAGE = '操作未完成，请按状态栏提示处理。'

const EVENTS: ReadonlyArray<{ key: string; title: string }> = [
  { key: 'on_end', title: '目标结束' },
  { key: 'on_timeout', title: '运行超时' },
  { key: 'on_wait_timeout', title: '等待启动超时' },
  { key: 'on_external', title: '外部程序执行通知' },
]

const notice = ref('')
const addOpen = ref(false)
const selectedProvider = ref('')
const root = ref<HTMLElement | null>(null)
const eventRefs = new Map<string, InstanceType<typeof EventRow>>()
const channelRefs = new Map<string, InstanceType<typeof ChannelRow>>()

const state = computed(() => props.client.state.value)
const rows = computed<Record<string, string[]>>(
  () => state.value?.rows ?? {})
const items = computed<
  Record<string, Record<string, Record<string, RawValue>>>
>(() => state.value?.items ?? {})

const channelIds = computed(() => rows.value[CHANNEL_KEY] ?? [])

const testInProgress = computed(() => {
  const test = state.value?.test
  if (test === null || test === undefined) {
    return false
  }
  return test.stage === 'preparing'
    || test.stage === 'running'
    || test.stage === 'reaping'
})

const notifyBusy = computed(() => {
  const test = state.value?.test
  return test !== null && test !== undefined
    && test.kind === 'notify' && testInProgress.value
})

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseFields(value: unknown): CatalogField[] {
  if (!Array.isArray(value)) {
    return []
  }
  return value.filter(isRecord).map((entry) => ({
    name: String(entry.name ?? ''),
    required: entry.required === true,
    secret: entry.secret === true,
    label: String(entry.label ?? entry.name ?? ''),
  })).filter((entry) => entry.name !== '')
}

const catalog = computed<CatalogEntry[]>(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  const value = pageData.channel_catalog
  if (!Array.isArray(value)) {
    return []
  }
  return value.filter(isRecord).map((entry) => ({
    provider: String(entry.provider ?? ''),
    label: String(entry.label ?? entry.provider ?? ''),
    fields: parseFields(entry.fields),
  })).filter((entry) => entry.provider !== '')
})

const catalogByProvider = computed(() => {
  const map = new Map<string, CatalogEntry>()
  for (const entry of catalog.value) {
    map.set(entry.provider, entry)
  }
  return map
})

function parseVariables(value: unknown): VariableOption[] {
  if (!Array.isArray(value)) {
    return []
  }
  return value.filter(isRecord).map((entry) => ({
    name: String(entry.name ?? ''),
    label: String(entry.label ?? entry.name ?? ''),
  })).filter((entry) => entry.name !== '')
}

const eventVariables = computed<Record<string, VariableOption[]>>(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  const value = pageData.event_variables
  if (!isRecord(value)) {
    return {}
  }
  const result: Record<string, VariableOption[]> = {}
  for (const [key, entries] of Object.entries(value)) {
    result[key] = parseVariables(entries)
  }
  return result
})

const screenshotVariables = computed<VariableOption[]>(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  return parseVariables(pageData.screenshot_variables)
})

const retryInterval = useDraft({
  path: ['push', 'retry', 'interval'],
  item_id: null,
}, props.client)
const retryCount = useDraft({
  path: ['push', 'retry', 'max_count'],
  item_id: null,
}, props.client)

const drafts: Draft[] = [retryInterval, retryCount]

const retryIntervalText = computed(() => {
  const value = retryInterval.value.value
  return typeof value === 'string' ? value : ''
})
const retryCountText = computed(() => {
  const value = retryCount.value.value
  return typeof value === 'string' ? value : ''
})
const retryError = computed(
  () => drafts.map((draft) => draft.error.value).find(
    (message) => message !== null) ?? null)

function channelValues(itemId: string): Record<string, RawValue> {
  return items.value[CHANNEL_KEY]?.[itemId] ?? {}
}

function channelProvider(itemId: string): string {
  const value = channelValues(itemId).provider
  return typeof value === 'string' ? value : ''
}

function catalogFor(provider: string): CatalogEntry | null {
  return catalogByProvider.value.get(provider) ?? null
}

function variablesFor(eventKey: string): VariableOption[] {
  return eventVariables.value[eventKey] ?? []
}

async function runList(
  name: ActionName,
  payload: Record<string, unknown>,
): Promise<void> {
  notice.value = ''
  try {
    const reply = await props.client.runAction(name, payload)
    if (reply.status !== 'ok') {
      notice.value = FAIL_MESSAGE
    }
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

function moveChannel(itemId: string, offset: -1 | 1): void {
  void runList('list_move', { list: 'channels', item_id: itemId, offset })
}

function deleteChannel(itemId: string): void {
  void runList('list_delete', { list: 'channels', item_id: itemId })
}

/** 无通道或其他测试占用时只提示，不发起通知测试。 */
function startNotifyTest(): void {
  if (testInProgress.value) {
    return
  }
  if (channelIds.value.length === 0) {
    notice.value = '请先添加推送通道'
    return
  }
  notice.value = ''
  openTest('notify')
}

const adding = ref(false)

/** 新增通道前清空上次的选择和错误。 */
function openAddChannel(): void {
  notice.value = ''
  selectedProvider.value = ''
  addOpen.value = true
  pageModalOpen.value = true
}

function closeAddChannel(): void {
  addOpen.value = false
  pageModalOpen.value = false
}

async function confirmAddChannel(): Promise<void> {
  const provider = selectedProvider.value
  if (provider === '') {
    return
  }
  if (adding.value) return
  adding.value = true
  await runList('list_add', { list: 'channels', provider })
  adding.value = false
  if (!notice.value) closeAddChannel()
}

function onRetryIntervalInput(value: string): void {
  retryInterval.setInput(value)
}

function onRetryCountInput(value: string): void {
  retryCount.setInput(value)
}

function setEventRef(
  key: string,
  element: Element | ComponentPublicInstance | null,
): void {
  if (element === null) {
    eventRefs.delete(key)
    return
  }
  eventRefs.set(key, element as InstanceType<typeof EventRow>)
}

function setChannelRef(
  itemId: string,
  element: Element | ComponentPublicInstance | null,
): void {
  if (element === null) {
    channelRefs.delete(itemId)
    return
  }
  channelRefs.set(itemId, element as InstanceType<typeof ChannelRow>)
}

/** 定位诊断字段前，先展开对应事件行或通道行。 */
function prepareFocus(field: string): void {
  const eventMatch = /^push\.templates\.([^.]+)\./.exec(field)
  if (eventMatch !== null) {
    eventRefs.get(eventMatch[1])?.expand()
    return
  }
  const channelMatch = /^push\.push_channel_settings\.channels\[([^\]]+)\]\./
    .exec(field)
  if (channelMatch !== null) {
    channelRefs.get(channelMatch[1])?.expand()
  }
}

useFieldFocus({ page: 'push', root, prepare: prepareFocus })

onBeforeUnmount(() => {
  if (addOpen.value) {
    pageModalOpen.value = false
  }
})
</script>

<template>
  <section ref="root" class="page" data-page-root="push">
    <header class="page-heading">
      <h1>推送设置</h1>
      <div class="actions">
        <button
          class="button button-secondary"
          type="button"
          data-action="notify_test"
          :disabled="testInProgress"
          @click="startNotifyTest"
        >
          {{ notifyBusy ? '发送中…' : '通知测试' }}
        </button>
      </div>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="testNotice" class="notice success" role="status">{{ testNotice }}</p>
    <p v-if="retryError" class="notice" role="status">{{ retryError }}</p>

    <section class="card" data-card="channels">
      <div class="card-head">
        <h2 class="card-title">推送通道</h2>
        <div class="card-actions">
          <button
            class="button"
            type="button"
            data-action="add_channel"
            @click="openAddChannel"
          >
            ＋ 添加通道
          </button>
        </div>
      </div>
      <p class="hint">展开通道可填写参数；未配置的必填参数会标为需要填写。</p>
      <ReorderList
        :items="channelIds"
        list="channels"
        label="推送通道"
        @move="moveChannel"
        @delete="deleteChannel"
      >
        <template #default="{ itemId }">
          <ChannelRow
            :ref="(el) => setChannelRef(itemId, el)"
            :client="client"
            :item-id="itemId"
            :provider="channelProvider(itemId)"
            :values="channelValues(itemId)"
            :catalog="catalogFor(channelProvider(itemId))"
          />
        </template>
      </ReorderList>
      <p v-if="channelIds.length === 0" class="hint">
        尚未添加推送通道。
      </p>
    </section>

    <section class="card" data-card="events">
      <h2 class="card-title">通知事件与消息</h2>
      <p class="hint">预览只生成模拟文本，不会发送消息或执行截图。</p>
      <EventRow
        v-for="event in EVENTS"
        :key="event.key"
        :ref="(el) => setEventRef(event.key, el)"
        :client="client"
        :event-key="event.key"
        :title="event.title"
        :variables="variablesFor(event.key)"
        :screenshot-variables="screenshotVariables"
      />
    </section>

    <section class="card field-grid" data-card="retry">
      <h2 class="card-title">错误处理</h2>
      <RawInput
        label="重试间隔"
        field="push.retry.interval"
        :model-value="retryIntervalText"
        @input="onRetryIntervalInput"
        @compositionstart="retryInterval.beginComposition"
        @compositionend="retryInterval.endComposition"
      />
      <RawInput
        label="最大重试次数"
        field="push.retry.max_count"
        inputmode="numeric"
        :model-value="retryCountText"
        @input="onRetryCountInput"
        @compositionstart="retryCount.beginComposition"
        @compositionend="retryCount.endComposition"
      />
    </section>

    <ModalDialog v-if="addOpen" aria-label="添加通道" @dismiss="closeAddChannel">
      <div class="modal-head">
        <h2 class="modal-title">添加通道</h2>
        <button
          class="icon-button"
          type="button"
          data-action="close_channel_dialog"
          title="关闭"
          aria-label="关闭"
          @click="closeAddChannel"
        >
          ×
        </button>
      </div>
      <p class="modal-message">选择通道后，在列表中展开填写参数。</p>
      <select
        v-model="selectedProvider"
        class="control modal-select"
        autofocus
        aria-label="推送通道"
        data-channel-select
      >
        <option value="">请选择通道</option>
        <option
          v-for="entry in catalog"
          :key="entry.provider"
          :value="entry.provider"
        >
          {{ entry.label }}
        </option>
      </select>
      <p v-if="notice" class="notice" role="alert">{{ notice }}</p>
      <div class="modal-actions">
        <button
          class="button button-secondary"
          type="button"
          data-action="close_channel_dialog"
          @click="closeAddChannel"
        >
          取消
        </button>
        <button
          class="button"
          type="button"
          data-action="list_add"
          :disabled="adding || selectedProvider === ''"
          @click="confirmAddChannel"
        >
          添加
        </button>
      </div>
    </ModalDialog>
  </section>
</template>
