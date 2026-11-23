<script setup lang="ts">
import { computed, ref } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import type { ActionName } from '../bridge/contracts'
import PathInput from '../components/PathInput.vue'
import RawInput from '../components/RawInput.vue'
import { useDraft, type Draft } from '../composables/useDraft'

const props = defineProps<{
  client: BridgeClient
}>()

const logDirectory = useDraft(
  { path: ['log', 'log_directory'], item_id: null }, props.client)
const maxLogFiles = useDraft(
  { path: ['log', 'max_log_files'], item_id: null }, props.client)
const retentionDays = useDraft(
  { path: ['log', 'retention_days'], item_id: null }, props.client)

const drafts: Draft[] = [logDirectory, maxLogFiles, retentionDays]
const notice = ref('')

function textOf(draft: Draft): string {
  return draft.value.value === null ? '' : String(draft.value.value)
}

const directoryText = computed(() => textOf(logDirectory))
const maxFilesText = computed(() => textOf(maxLogFiles))
const retentionText = computed(() => textOf(retentionDays))
const draftError = computed(
  () => logDirectory.error.value
    ?? maxLogFiles.error.value
    ?? retentionDays.error.value)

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

function selectDirectory(): void {
  void run('select_path', {
    purpose: 'directory',
    field: { path: ['log', 'log_directory'], item_id: null },
  })
}

function clearDirectory(): void {
  logDirectory.setInput('')
}

function openDirectory(): void {
  void run('open_log_dir')
}
</script>

<template>
  <section class="page" data-page-root="logs">
    <header class="page-heading">
      <h1>日志设置</h1>
      <div class="actions">
        <button
          class="button"
          type="button"
          data-action="open_log_dir"
          @click="openDirectory"
        >
          打开日志目录
        </button>
      </div>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="draftError" class="notice" role="status">{{ draftError }}</p>
    <section class="card">
      <h2 class="card-title">保存位置</h2>
      <PathInput
        label="日志目录"
        field="log.log_directory"
        :model-value="directoryText"
        hint="相对路径以程序目录为起点。"
        @input="logDirectory.setInput"
        @compositionstart="logDirectory.beginComposition"
        @compositionend="logDirectory.endComposition"
        @select="selectDirectory"
        @clear="clearDirectory"
      />
    </section>
    <section class="card">
      <h2 class="card-title">保留策略</h2>
      <RawInput
        label="最大日志数"
        field="log.max_log_files"
        inputmode="numeric"
        :model-value="maxFilesText"
        @input="maxLogFiles.setInput"
        @compositionstart="maxLogFiles.beginComposition"
        @compositionend="maxLogFiles.endComposition"
      />
      <RawInput
        label="保留天数"
        field="log.retention_days"
        inputmode="numeric"
        :model-value="retentionText"
        @input="retentionDays.setInput"
        @compositionstart="retentionDays.beginComposition"
        @compositionend="retentionDays.endComposition"
      />
    </section>
  </section>
</template>
