<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import type { TestKind, TestView } from '../bridge/contracts'
import {
  closeTest,
  dismissedRequestId,
} from '../test-flow'

const props = defineProps<{
  client: BridgeClient
  kind: TestKind
}>()

const RESTORABLE: ReadonlySet<TestKind> = new Set(['capture', 'upload'])
const IMAGE_PATTERN = /\.(png|jpe?g)$/i

const source = ref<'window' | 'adb'>('window')
const target = ref('')
const hostId = ref('')
const imagePath = ref('')
const message = ref('')
let preparingRequest: Promise<void> | null = null
let preparationId: string | null = null
let cancelling = false
let selecting = false

const test = computed<TestView | null>(() => (
  (props.client.state.value?.test ?? null) as unknown as TestView | null))
const stage = computed(() => test.value?.stage ?? 'idle')
const phase = computed(() => test.value?.phase ?? null)
const ownPreparation = computed(() => (
  test.value !== null
  && test.value.stage === 'preparing'
  && test.value.kind === props.kind))
const awaitingParameters = computed(() => (
  ownPreparation.value && phase.value === 'awaiting_parameters'))
const awaitingPath = computed(() => (
  ownPreparation.value && phase.value === 'awaiting_path'))
const saving = computed(() => (
  ownPreparation.value
  && phase.value === 'awaiting_save'
  && (test.value?.options.length ?? 0) === 0))

const title = computed(() => {
  if (props.kind === 'capture') {
    return '截图测试'
  }
  if (props.kind === 'upload') {
    return '上传测试'
  }
  return '通知测试'
})

const sourcePrompt = computed(() => (
  source.value === 'window' ? '请输入窗口标题' : '请输入 ADB 地址'))

const waitingText = computed(() => {
  if (saving.value) {
    return '正在保存配置…'
  }
  if (stage.value === 'reaping') {
    return '正在取消…'
  }
  if (stage.value === 'running') {
    return '测试运行中…'
  }
  if (ownPreparation.value && phase.value === 'awaiting_path') {
    return '请先保存配置后再测试'
  }
  if (test.value !== null && test.value.stage === 'preparing') {
    return phase.value === 'awaiting_parameters'
      ? '请选择测试参数'
      : '等待确认…'
  }
  return '测试准备中…'
})

const imageHostIds = computed(
  () => props.client.state.value?.rows['push.screenshot.image_host'] ?? [])

const startDisabled = computed(() => {
  if (props.kind === 'capture') {
    return target.value.trim() === ''
  }
  if (props.kind === 'upload') {
    return hostId.value === '' || imagePath.value === ''
  }
  return false
})

const imageName = computed(() => {
  const segments = imagePath.value.split(/[\\/]/).filter(
    (segment) => segment !== '')
  return segments.length > 0 ? segments[segments.length - 1] : imagePath.value
})

/** 返回图床在列表中的两位编号与提供方名称。 */
function hostLabel(itemId: string, index: number): string {
  const items = props.client.state.value?.items ?? {}
  const provider = items['push.screenshot.image_host']?.[itemId]?.provider
  return `${String(index + 1).padStart(2, '0')} · ${String(provider ?? '')}`
}

/** 返回准备失败时的安全提示。 */
function prepareMessage(code: string): string {
  if (code === 'test_busy') {
    return '已有测试正在进行，请稍后重试'
  }
  if (code === 'conflict' || code === 'busy') {
    return '配置存在保存冲突，请先处理'
  }
  if (code === 'test_unavailable') {
    return '测试功能暂不可用'
  }
  if (code === 'stale_document') {
    return '文档已变化，请重新打开测试'
  }
  return '测试准备未完成，请稍后重试'
}

/** 返回选择参数被拒绝时的安全提示。 */
function selectMessage(code: string): string {
  if (code === 'invalid_test_parameters') {
    return '测试参数无效，请重新选择'
  }
  if (code === 'test_stale' || code === 'stale_document') {
    return '文档已变化，请重新选择参数'
  }
  if (code === 'conflict' || code === 'busy') {
    return '配置存在保存冲突，请先处理'
  }
  if (code === 'incomplete') {
    return '配置不完整，请先补全'
  }
  if (code === 'no_document') {
    return '请先保存配置后再测试'
  }
  return '测试启动失败，请稍后重试'
}

/** 打开已有结果或运行中的测试，避免重复发起执行。 */
async function restore(): Promise<boolean> {
  const current = test.value
  if (current === null
      || current.kind !== props.kind
      || !RESTORABLE.has(props.kind)) {
    return false
  }
  if (!current.active && current.result === null) {
    return false
  }
  dismissedRequestId.value = null
  const reply = await props.client.runAction('show_result')
  if (reply.status !== 'ok') {
    return false
  }
  closeTest()
  return true
}

/** 打开选择弹窗时按当前状态发起准备或恢复结果。 */
async function begin(): Promise<void> {
  const current = test.value
  if (current !== null && current.stage === 'preparing') {
    if (current.kind !== props.kind) {
      message.value = '已有测试正在进行，请稍后重试'
    } else {
      preparationId = current.transaction_id
    }
    return
  }
  if (await restore()) {
    return
  }
  message.value = ''
  try {
    const reply = await props.client.runAction('prepare_test', {
      kind: props.kind,
    })
    if (reply.status !== 'ok') {
      message.value = prepareMessage(reply.code)
    } else {
      const prepared = reply.state.test as TestView | null
      if (prepared?.stage === 'preparing' && prepared.kind === props.kind) {
        preparationId = prepared.transaction_id
      }
    }
  } catch (cause) {
    message.value = cause instanceof BridgeError
      ? cause.message
      : '测试准备未完成，请稍后重试。'
  }
}

onMounted(() => {
  preparingRequest = begin()
})

/** 选择本地图片并校验扩展名。 */
async function chooseImage(): Promise<void> {
  message.value = ''
  const picked = await props.client.chooseImage()
  if (picked === null) {
    imagePath.value = ''
    return
  }
  if (!IMAGE_PATTERN.test(picked)) {
    imagePath.value = ''
    message.value = '请选择 PNG/JPG/JPEG 图片'
    return
  }
  imagePath.value = picked
}

/** 提交当前选择参数；关闭弹窗后由结果弹窗接管。 */
async function start(): Promise<void> {
  if (selecting || cancelling || !awaitingParameters.value) {
    return
  }
  selecting = true
  let parameters: Record<string, unknown> = {}
  if (props.kind === 'capture') {
    parameters = { source: source.value, target: target.value.trim() }
  } else if (props.kind === 'upload') {
    parameters = {
      host_item_id: hostId.value,
      image_path: imagePath.value,
    }
  }
  message.value = ''
  try {
    const reply = await props.client.runAction('select_test', {
      parameters,
      transaction_id: preparationId,
    })
    if (reply.status !== 'ok') {
      message.value = selectMessage(reply.code)
      return
    }
    closeTest()
  } catch (cause) {
    message.value = cause instanceof BridgeError
      ? cause.message
      : '测试启动失败，请稍后重试。'
  } finally {
    selecting = false
  }
}

/** 取消选择：仍持有准备权时释放，否则只关闭本地弹窗。 */
async function cancel(): Promise<void> {
  if (cancelling) {
    return
  }
  cancelling = true
  if (selecting) {
    message.value = '正在启动测试，请在结果窗口取消。'
    cancelling = false
    return
  }
  if (preparingRequest !== null) {
    await preparingRequest
    preparingRequest = null
  }
  const current = test.value
  if (current !== null
      && current.stage === 'preparing'
      && current.kind === props.kind
      && current.transaction_id === preparationId) {
    try {
      await props.client.runAction('cancel_test', {
        transaction_id: preparationId,
      })
    } catch {
      message.value = '取消失败，请稍后重试'
      cancelling = false
      return
    }
  }
  closeTest()
}

const view = computed<TestView | null>(() => test.value)
</script>

<template>
  <div class="modal-backdrop">
    <div
      class="modal test-dialog"
      role="dialog"
      aria-modal="true"
      :aria-label="title"
      :data-test-dialog="kind"
    >
      <div class="modal-head">
        <h2 class="modal-title">{{ title }}</h2>
        <button
          class="icon-button"
          type="button"
          data-test-cancel
          title="关闭"
          aria-label="关闭"
          @click="cancel"
        >
          ×
        </button>
      </div>

      <template v-if="awaitingParameters && kind === 'capture'">
        <div class="segment" data-test-source-group>
          <button
            class="segment-button"
            :class="{ active: source === 'window' }"
            type="button"
            data-test-source="window"
            @click="source = 'window'"
          >
            窗口
          </button>
          <button
            class="segment-button"
            :class="{ active: source === 'adb' }"
            type="button"
            data-test-source="adb"
            @click="source = 'adb'"
          >
            ADB
          </button>
        </div>
        <label class="field">
          <span class="field-label">{{ sourcePrompt }}</span>
          <input
            v-model="target"
            class="control"
            type="text"
            data-test-target
          >
        </label>
      </template>

      <template v-else-if="awaitingParameters && kind === 'upload'">
        <p class="modal-message">选择单个图床与本地 PNG/JPG/JPEG 图片。</p>
        <div class="test-host-list">
          <label
            v-for="(itemId, index) in imageHostIds"
            :key="itemId"
            class="test-host-option"
          >
            <input
              v-model="hostId"
              class="test-host-radio"
              type="radio"
              :value="itemId"
              :data-test-host="itemId"
            >
            <span>{{ hostLabel(itemId, index) }}</span>
          </label>
          <p v-if="imageHostIds.length === 0" class="hint">
            尚未添加图床，请先在截图设置中添加。
          </p>
        </div>
        <div class="test-image-row" data-test-image>
          <button
            class="button button-secondary"
            type="button"
            data-test-image-button
            @click="chooseImage"
          >
            选择图片
          </button>
          <span v-if="imageName !== ''" class="test-image-name">
            {{ imageName }}
          </span>
        </div>
      </template>

      <template v-else-if="awaitingParameters && kind === 'notify'">
        <p class="modal-message">
          将向全部配置通道发送固定测试消息，无法撤回。
        </p>
      </template>

      <p v-else class="modal-message">{{ waitingText }}</p>

      <p v-if="message" class="notice" role="status">{{ message }}</p>

      <div class="modal-actions">
        <button
          class="button button-secondary"
          type="button"
          data-test-cancel
          @click="cancel"
        >
          取消
        </button>
        <button
          v-if="awaitingParameters"
          class="button"
          type="button"
          data-test-start
          :disabled="startDisabled"
          @click="start"
        >
          开始测试
        </button>
      </div>
      <p v-if="!ownPreparation && view !== null" class="hint">
        测试状态已变化，请关闭后重试。
      </p>
    </div>
  </div>
</template>
