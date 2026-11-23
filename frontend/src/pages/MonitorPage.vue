<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import type { ActionName } from '../bridge/contracts'
import CollapsibleCard from '../components/CollapsibleCard.vue'
import PathInput from '../components/PathInput.vue'
import RawInput from '../components/RawInput.vue'
import { useDraft, type Draft } from '../composables/useDraft'
import { focusRequest } from '../shell'

const props = defineProps<{
  client: BridgeClient
}>()

const mode = useDraft(
  { path: ['monitor', 'mode'], item_id: null }, props.client)
const target = useDraft(
  { path: ['monitor', 'target'], item_id: null }, props.client)
const launchArgs = useDraft(
  { path: ['monitor', 'launch', 'args'], item_id: null }, props.client)
const timeoutInterval = useDraft(
  { path: ['monitor', 'common', 'timeout_interval'], item_id: null },
  props.client)
const loopInterval = useDraft(
  { path: ['monitor', 'common', 'loop_interval'], item_id: null },
  props.client)
const timeoutThreshold = useDraft(
  { path: ['monitor', 'common', 'timeout_threshold'], item_id: null },
  props.client)
const maxWait = useDraft(
  { path: ['monitor', 'common', 'max_wait'], item_id: null }, props.client)
const checkInterval = useDraft(
  { path: ['monitor', 'common', 'check_interval'], item_id: null },
  props.client)
const lookback = useDraft(
  { path: ['monitor', 'watch', 'lookback_minutes'], item_id: null },
  props.client)

const drafts: Draft[] = [
  mode,
  target,
  launchArgs,
  timeoutInterval,
  loopInterval,
  timeoutThreshold,
  maxWait,
  checkInterval,
  lookback,
]

const root = ref<HTMLElement | null>(null)
const targetCard = ref<InstanceType<typeof CollapsibleCard> | null>(null)
const notice = ref('')

function textOf(draft: Draft): string {
  return draft.value.value === null ? '' : String(draft.value.value)
}

const modeValue = computed(() => textOf(mode))
const targetText = computed(() => textOf(target))
const launchArgsText = computed(() => textOf(launchArgs))
const timeoutIntervalText = computed(() => textOf(timeoutInterval))
const loopIntervalText = computed(() => textOf(loopInterval))
const timeoutThresholdText = computed(() => textOf(timeoutThreshold))
const maxWaitText = computed(() => textOf(maxWait))
const checkIntervalText = computed(() => textOf(checkInterval))
const lookbackText = computed(() => textOf(lookback))
const draftError = computed(
  () => drafts.map((draft) => draft.error.value).find(
    (message) => message !== null) ?? null)

const summaryKind = computed(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  const summary = pageData.summary as { monitor?: { kind?: unknown } } | undefined
  const kind = summary?.monitor?.kind
  return typeof kind === 'string' ? kind : 'unknown'
})
const targetKind = computed(() => {
  if (summaryKind.value === 'task') {
    return 'task'
  }
  if (summaryKind.value === 'file') {
    return 'file'
  }
  return 'unknown'
})
const isLaunch = computed(() => modeValue.value === 'launch')
const isProcess = computed(() => summaryKind.value === 'process')
const hiddenNotices = computed(() => {
  const diagnostics = props.client.state.value?.diagnostics ?? []
  return diagnostics.filter(
    (item) => item.kind === 'issue'
      && item.hidden === true
      && item.page === 'monitor')
})

async function run(
  name: ActionName,
  payload: Record<string, unknown> = {},
  selected: readonly Draft[] = drafts,
): Promise<void> {
  notice.value = ''
  try {
    const reply = await props.client.commitAndRun(name, payload, selected)
    if (reply.status !== 'ok') {
      notice.value = '操作未完成，请按状态栏提示处理。'
    }
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

function setTargetKind(kind: 'file' | 'task'): void {
  if (targetKind.value === kind) {
    return
  }
  void run('monitor_target_kind', { kind })
}

function selectTargetFile(): void {
  void run('select_path', {
    purpose: 'file',
    field: { path: ['monitor', 'target'], item_id: null },
  }, [target])
}

watch(focusRequest, async (request) => {
  if (request === null || request.page !== 'monitor') {
    return
  }
  targetCard.value?.expand()
  await nextTick()
  const element = root.value?.querySelector<HTMLElement>(
    `[data-field="${request.field}"]`)
  element?.focus()
}, { immediate: true })
</script>

<template>
  <section ref="root" class="page" data-page-root="monitor">
    <header class="page-heading">
      <h1>监视设置</h1>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="draftError" class="notice" role="status">{{ draftError }}</p>

    <section class="card">
      <h2 class="card-title">运行方式</h2>
      <div class="segment" role="group" aria-label="运行方式">
        <button
          class="segment-button"
          :class="{ active: modeValue === 'watch' }"
          type="button"
          data-mode="watch"
          @click="mode.setInput('watch')"
        >
          等待目标运行
        </button>
        <button
          class="segment-button"
          :class="{ active: modeValue === 'launch' }"
          type="button"
          data-mode="launch"
          @click="mode.setInput('launch')"
        >
          主动启动并监视
        </button>
      </div>
    </section>

    <CollapsibleCard ref="targetCard" title="监视目标">
      <div class="segment" role="group" aria-label="目标类型">
        <button
          class="segment-button"
          :class="{ active: targetKind === 'file' }"
          type="button"
          data-action="monitor_target_kind"
          data-kind="file"
          @click="setTargetKind('file')"
        >
          程序文件
        </button>
        <button
          class="segment-button"
          :class="{ active: targetKind === 'task' }"
          type="button"
          data-action="monitor_target_kind"
          data-kind="task"
          @click="setTargetKind('task')"
        >
          计划任务
        </button>
      </div>

      <template v-if="targetKind === 'file'">
        <PathInput
          label="目标位置"
          field="monitor.target"
          :model-value="targetText"
          placeholder="程序文件绝对路径"
          @input="target.setInput"
          @compositionstart="target.beginComposition"
          @compositionend="target.endComposition"
          @select="selectTargetFile"
          @clear="target.setInput('')"
        />
      </template>
      <template v-else-if="targetKind === 'task'">
        <RawInput
          label="计划任务完整路径"
          field="monitor.target"
          :model-value="targetText"
          @input="target.setInput"
          @compositionstart="target.beginComposition"
          @compositionend="target.endComposition"
        />
      </template>
      <template v-else>
        <RawInput
          label="目标位置"
          field="monitor.target"
          :model-value="targetText"
          @input="target.setInput"
          @compositionstart="target.beginComposition"
          @compositionend="target.endComposition"
        />
        <p v-if="isProcess" class="hint">
          此目标需在 YAML 中编辑。
        </p>
      </template>

      <template v-if="isLaunch && targetKind === 'file'">
        <RawInput
          label="启动参数"
          field="monitor.launch.args"
          :model-value="launchArgsText"
          @input="launchArgs.setInput"
          @compositionstart="launchArgs.beginComposition"
          @compositionend="launchArgs.endComposition"
        />
      </template>

      <p
        v-for="(item, index) in hiddenNotices"
        :key="index"
        class="hint"
      >
        {{ item.message }}：该字段需在 YAML 中编辑。
      </p>
    </CollapsibleCard>

    <section class="card">
      <h2 class="card-title">时间设置</h2>
      <RawInput
        label="最长等待时间"
        field="monitor.common.max_wait"
        :model-value="maxWaitText"
        @input="maxWait.setInput"
        @compositionstart="maxWait.beginComposition"
        @compositionend="maxWait.endComposition"
      />
      <RawInput
        label="检查间隔"
        field="monitor.common.check_interval"
        :model-value="checkIntervalText"
        @input="checkInterval.setInput"
        @compositionstart="checkInterval.beginComposition"
        @compositionend="checkInterval.endComposition"
      />
      <RawInput
        label="超时间隔"
        field="monitor.common.timeout_interval"
        :model-value="timeoutIntervalText"
        @input="timeoutInterval.setInput"
        @compositionstart="timeoutInterval.beginComposition"
        @compositionend="timeoutInterval.endComposition"
      />
      <RawInput
        label="循环间隔"
        field="monitor.common.loop_interval"
        :model-value="loopIntervalText"
        @input="loopInterval.setInput"
        @compositionstart="loopInterval.beginComposition"
        @compositionend="loopInterval.endComposition"
      />
      <RawInput
        label="触发次数阈值"
        field="monitor.common.timeout_threshold"
        inputmode="numeric"
        :model-value="timeoutThresholdText"
        @input="timeoutThreshold.setInput"
        @compositionstart="timeoutThreshold.beginComposition"
        @compositionend="timeoutThreshold.endComposition"
      />
      <RawInput
        label="回看分钟数"
        field="monitor.watch.lookback_minutes"
        inputmode="numeric"
        :model-value="lookbackText"
        @input="lookback.setInput"
        @compositionstart="lookback.beginComposition"
        @compositionend="lookback.endComposition"
      />
    </section>
  </section>
</template>
