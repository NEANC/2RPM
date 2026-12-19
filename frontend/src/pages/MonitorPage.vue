<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import type { ActionName } from '../bridge/contracts'
import CollapsibleCard from '../components/CollapsibleCard.vue'
import PathInput from '../components/PathInput.vue'
import RawInput from '../components/RawInput.vue'
import { useFieldFocus } from '../composables/useFieldFocus'
import { useDraft, type Draft } from '../composables/useDraft'

const props = defineProps<{
  client: BridgeClient
}>()

/** 本地目标分类；与后端摘要的分类集合保持一致。 */
type LocalKind = 'file' | 'task' | 'process' | 'unknown'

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

/** 把后端摘要分类规范化为本地分类。 */
function toLocalKind(value: string): LocalKind {
  if (value === 'file' || value === 'task' || value === 'process') {
    return value
  }
  return 'unknown'
}

const targetKind = ref<LocalKind>(toLocalKind(summaryKind.value))
const userChosen = ref(false)
let kindSelection = 0
let kindPending = false

const documentIdentity = computed(() => {
  const document = props.client.state.value?.document
  return document === undefined
    ? ''
    : `${document.document_id}:${document.generation}`
})

const isLaunch = computed(() => modeValue.value === 'launch')
const targetLabel = computed(() => {
  if (targetKind.value === 'process') return '当前进程名（只读）'
  return targetKind.value === 'task' ? '计划任务完整路径' : '目标位置'
})
const targetPlaceholder = computed(
  () => (targetKind.value === 'file' ? '程序文件绝对路径' : ''))
const showTargetPicker = computed(() => targetKind.value === 'file')
const showProcessHint = computed(() => targetKind.value === 'process')

const hiddenNotices = computed(() => {
  const diagnostics = props.client.state.value?.diagnostics ?? []
  return diagnostics.filter(
    (item) => item.kind === 'issue'
      && item.hidden === true
      && item.page === 'monitor')
})

watch(summaryKind, (kind) => {
  if (userChosen.value) {
    return
  }
  targetKind.value = toLocalKind(kind)
}, { immediate: true })

watch(documentIdentity, () => {
  kindSelection += 1
  kindPending = false
  notice.value = ''
  userChosen.value = false
  targetKind.value = toLocalKind(summaryKind.value)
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

async function setTargetKind(kind: 'file' | 'task'): Promise<void> {
  if (kindPending || targetKind.value === kind) {
    return
  }
  kindPending = true
  const previous = targetKind.value
  const selection = ++kindSelection
  targetKind.value = kind
  userChosen.value = true
  notice.value = ''
  try {
    const reply = await props.client.commitAndRun(
      'monitor_target_kind', { kind }, drafts)
    if (reply.status !== 'ok' && selection === kindSelection) {
      targetKind.value = previous
      userChosen.value = false
      notice.value = '操作未完成，请按状态栏提示处理。'
    }
  } catch (cause) {
    if (selection !== kindSelection) {
      return
    }
    targetKind.value = previous
    userChosen.value = false
    notice.value = cause instanceof BridgeError
      ? cause.message : '操作未完成，请稍后重试。'
  } finally {
    if (selection === kindSelection) {
      kindPending = false
    }
  }
}

/** 输入不完整的路径时保留当前类型，避免中途识别成进程名而锁住输入。 */
function editTarget(value: string): void {
  userChosen.value = true
  target.setInput(value)
}

/** 在文件选择器中更换监视程序。 */
function selectTargetFile(): void {
  void run('select_path', {
    purpose: 'file',
    field: { path: ['monitor', 'target'], item_id: null },
  }, [target])
}

/** 定位诊断字段前，先把目标卡展开。 */
function prepareFocus(field: string): void {
  if (field === 'monitor.target' || field === 'monitor.launch.args') {
    targetCard.value?.expand()
  }
}

useFieldFocus({ page: 'monitor', root, prepare: prepareFocus })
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
      <div
        class="segment"
        role="group"
        aria-label="运行方式"
        data-field="monitor.mode"
        tabindex="-1"
      >
        <button
          class="segment-button"
          :class="{ active: modeValue === 'watch' }"
          :aria-pressed="modeValue === 'watch'"
          type="button"
          data-mode="watch"
          @click="mode.setInput('watch')"
        >
          等待目标运行
        </button>
        <button
          class="segment-button"
          :class="{ active: modeValue === 'launch' }"
          :aria-pressed="modeValue === 'launch'"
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
          :aria-pressed="targetKind === 'file'"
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
          :aria-pressed="targetKind === 'task'"
          type="button"
          data-action="monitor_target_kind"
          data-kind="task"
          @click="setTargetKind('task')"
        >
          计划任务
        </button>
      </div>
      <p v-if="targetKind !== toLocalKind(summaryKind)" class="hint">
        当前配置仍为{{ summaryKind === 'file' ? '程序文件' : summaryKind === 'process' ? '进程名' : '原目标类型' }}，请填写新目标。
      </p>

      <PathInput
        :label="targetLabel"
        field="monitor.target"
        :model-value="targetText"
        :placeholder="targetPlaceholder"
        :show-picker="showTargetPicker"
        :readonly="showProcessHint"
        @input="editTarget"
        @compositionstart="target.beginComposition"
        @compositionend="target.endComposition"
        @select="selectTargetFile"
        @clear="editTarget('')"
      />
      <p v-if="showProcessHint" class="hint">
        此目标需在 YAML 中编辑。要更换目标，请先选择「程序文件」或「计划任务」。
      </p>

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

    <section class="card field-grid">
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
