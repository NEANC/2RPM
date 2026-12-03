<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { BridgeClient } from '../bridge/client'
import type { TestView } from '../bridge/contracts'
import { dismissedRequestId, openTest } from '../test-flow'

const props = defineProps<{
  client: BridgeClient
  view: TestView
}>()

const emit = defineEmits<{
  (event: 'close'): void
}>()

const STATUS_LABELS: Record<string, string> = {
  success: '成功',
  failure: '失败',
  partial: '部分成功',
  cancelled: '已取消',
}

const previewSrc = ref<string | null>(null)
const previewFailed = ref(false)
const retryPending = ref(false)

const result = computed(() => props.view.result)
const running = computed(
  () => props.view.stage === 'running' || props.view.stage === 'reaping')

const statusText = computed(() => {
  if (props.view.stage === 'reaping') {
    return '正在取消…'
  }
  if (props.view.stage === 'running') {
    return '测试运行中…'
  }
  const status = result.value?.status ?? ''
  return STATUS_LABELS[status] ?? ''
})

const stale = computed(() => {
  const current = props.client.state.value
  const previous = result.value
  if (current === null || previous === null) {
    return false
  }
  return previous.revision !== current.revision
    || previous.document.document_id !== current.document.document_id
    || previous.document.generation !== current.document.generation
})

const showUrl = computed(() => (
  result.value !== null
  && result.value.status === 'success'
  && typeof result.value.upload_url === 'string'
  && result.value.upload_url !== ''))

const retryable = computed(() => (
  !running.value
  && result.value !== null
  && (props.view.kind === 'capture' || props.view.kind === 'upload')))

/** 加载测试截图预览；空标识或失败时不冒充图像。 */
async function loadPreview(previewId: string | null): Promise<void> {
  previewSrc.value = null
  previewFailed.value = false
  if (previewId === null || previewId === '') {
    return
  }
  const data = await props.client.preview(previewId)
  if (props.view.result?.preview_id !== previewId) {
    return
  }
  if (data === null) {
    previewFailed.value = true
    return
  }
  previewSrc.value = data
}

watch(
  () => result.value?.preview_id ?? null,
  (previewId) => {
    void loadPreview(previewId)
  },
  { immediate: true },
)

/** 返回通道结果的展示状态。 */
function channelStatus(status: string): string {
  return STATUS_LABELS[status] ?? status
}

/** 运行中请求取消当前测试。 */
async function cancelTest(): Promise<void> {
  await props.client.runAction('cancel_test', {
    active_request_id: props.view.request_id,
  })
}

/** 回到选择弹窗重新确认参数，不复用旧选择。 */
async function retry(): Promise<void> {
  if (retryPending.value) {
    return
  }
  const kind = props.view.kind
  if (kind !== 'capture' && kind !== 'upload') {
    return
  }
  retryPending.value = true
  try {
    const reply = await props.client.runAction('retry_test')
    if (reply.status !== 'ok') {
      return
    }
    dismissedRequestId.value = null
    openTest(kind)
  } finally {
    retryPending.value = false
  }
}
</script>

<template>
  <div class="modal-backdrop">
    <div
      class="modal test-result"
      role="dialog"
      aria-modal="true"
      aria-label="测试结果"
      data-test-result
      :data-test-kind="view.kind ?? ''"
    >
      <div class="modal-head">
        <h2 class="modal-title">测试结果</h2>
        <button
          class="icon-button"
          type="button"
          data-test-close
          :disabled="retryPending"
          title="关闭"
          aria-label="关闭"
          @click="emit('close')"
        >
          ×
        </button>
      </div>

      <p class="modal-message" data-test-status>{{ statusText }}</p>

      <template v-if="!running && result !== null">
        <p v-if="stale" class="hint" data-test-stale>对应先前草稿</p>
        <p v-if="result.problem !== ''" class="notice" data-test-problem>
          {{ result.problem }}
        </p>
        <p v-if="result.solution !== ''" class="hint" data-test-solution>
          解决方案：{{ result.solution }}
        </p>
        <p v-if="showUrl" class="summary-row" data-test-url>
          <span>回调地址</span>
          <span class="summary-value">{{ result.upload_url }}</span>
        </p>
        <img
          v-if="previewSrc !== null"
          class="test-preview"
          data-test-preview
          :src="previewSrc"
          alt="测试截图"
        >
        <p v-else-if="previewFailed" class="hint">预览不可用</p>
        <ul
          v-if="result.channels.length > 0"
          class="test-channels"
        >
          <li
            v-for="(channel, index) in result.channels"
            :key="`${channel.provider}-${index}`"
            class="test-channel"
            data-test-channel
          >
            <span class="test-channel-name">{{ channel.provider }}</span>
            <span class="test-channel-status">
              {{ channelStatus(channel.status) }}
            </span>
            <span v-if="channel.reason !== ''" class="test-channel-reason">
              {{ channel.reason }}
            </span>
          </li>
        </ul>
      </template>

      <div class="modal-actions">
        <button
          v-if="running"
          class="button button-secondary"
          type="button"
          data-test-cancel
          @click="cancelTest"
        >
          取消测试
        </button>
        <button
          v-else-if="retryable"
          class="button"
          type="button"
          data-test-retry
          @click="retry"
        >
          重新测试
        </button>
      </div>
    </div>
  </div>
</template>
