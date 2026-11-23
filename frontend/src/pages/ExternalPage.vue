<script setup lang="ts">
import { computed, ref } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import type { ActionName } from '../bridge/contracts'
import PathInput from '../components/PathInput.vue'
import RawInput from '../components/RawInput.vue'
import { useFieldFocus } from '../composables/useFieldFocus'
import { useDraft, type Draft } from '../composables/useDraft'

const props = defineProps<{
  client: BridgeClient
}>()

const onEnd = useDraft(
  { path: ['external', 'on_end'], item_id: null }, props.client)
const onTimeout = useDraft(
  { path: ['external', 'on_timeout'], item_id: null }, props.client)
const onWaitTimeout = useDraft(
  { path: ['external', 'on_wait_timeout'], item_id: null }, props.client)
const threshold = useDraft(
  { path: ['monitor', 'common', 'timeout_threshold'], item_id: null },
  props.client)

const drafts: Draft[] = [onEnd, onTimeout, onWaitTimeout, threshold]
const notice = ref('')
const root = ref<HTMLElement | null>(null)

function textOf(draft: Draft): string {
  return draft.value.value === null ? '' : String(draft.value.value)
}

const onEndText = computed(() => textOf(onEnd))
const onTimeoutText = computed(() => textOf(onTimeout))
const onWaitTimeoutText = computed(() => textOf(onWaitTimeout))
const thresholdText = computed(() => textOf(threshold))
const draftError = computed(
  () => onEnd.error.value
    ?? onTimeout.error.value
    ?? onWaitTimeout.error.value
    ?? threshold.error.value)

async function run(
  name: ActionName,
  payload: Record<string, unknown> = {},
): Promise<void> {
  notice.value = ''
  try {
    const reply = await props.client.commitAndRun(name, payload, drafts)
    if (reply.status !== 'ok') {
      notice.value = '操作未完成，请按状态栏提示处理。'
    }
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

function selectFile(path: string[]): void {
  void run('select_path', {
    purpose: 'file',
    field: { path, item_id: null },
  })
}

useFieldFocus({ page: 'external', root })
</script>

<template>
  <section ref="root" class="page" data-page-root="external">
    <header class="page-heading">
      <h1>外部程序设置</h1>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="draftError" class="notice" role="status">{{ draftError }}</p>
    <section class="card">
      <h2 class="card-title">目标结束</h2>
      <p class="hint">监视中的目标进程结束后触发。</p>
      <PathInput
        label="外部程序路径"
        field="external.on_end"
        :model-value="onEndText"
        placeholder="留空则不执行"
        @input="onEnd.setInput"
        @compositionstart="onEnd.beginComposition"
        @compositionend="onEnd.endComposition"
        @select="selectFile(['external', 'on_end'])"
        @clear="onEnd.setInput('')"
      />
    </section>
    <section class="card">
      <h2 class="card-title">运行超时</h2>
      <p class="hint">同一进程的运行超时告警次数达到阈值的整数倍时触发。</p>
      <PathInput
        label="外部程序路径"
        field="external.on_timeout"
        :model-value="onTimeoutText"
        placeholder="留空则不执行"
        @input="onTimeout.setInput"
        @compositionstart="onTimeout.beginComposition"
        @compositionend="onTimeout.endComposition"
        @select="selectFile(['external', 'on_timeout'])"
        @clear="onTimeout.setInput('')"
      />
      <RawInput
        label="触发次数阈值"
        field="monitor.common.timeout_threshold"
        inputmode="numeric"
        :model-value="thresholdText"
        @input="threshold.setInput"
        @compositionstart="threshold.beginComposition"
        @compositionend="threshold.endComposition"
      />
    </section>
    <section class="card">
      <h2 class="card-title">等待启动超时</h2>
      <p class="hint">超过最长等待时间仍未找到目标进程时触发。</p>
      <PathInput
        label="外部程序路径"
        field="external.on_wait_timeout"
        :model-value="onWaitTimeoutText"
        placeholder="留空则不执行"
        @input="onWaitTimeout.setInput"
        @compositionstart="onWaitTimeout.beginComposition"
        @compositionend="onWaitTimeout.endComposition"
        @select="selectFile(['external', 'on_wait_timeout'])"
        @clear="onWaitTimeout.setInput('')"
      />
    </section>
  </section>
</template>
