<script setup lang="ts">
import { computed, ref } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import NumberInput from '../components/NumberInput.vue'
import RawInput from '../components/RawInput.vue'
import { useDraft } from '../composables/useDraft'

const props = defineProps<{
  client: BridgeClient
}>()

const maxFiles = useDraft(
  { path: ['log', 'max_log_files'], item_id: null }, props.client)
const logDirectory = useDraft(
  { path: ['log', 'log_directory'], item_id: null }, props.client)

const notice = ref('')

const maxFilesText = computed(() => (
  maxFiles.value.value === null ? '' : String(maxFiles.value.value)))
const logDirectoryText = computed(() => (
  logDirectory.value.value === null ? '' : String(logDirectory.value.value)))
const draftError = computed(
  () => maxFiles.error.value ?? logDirectory.error.value)

async function save(): Promise<void> {
  notice.value = ''
  try {
    await maxFiles.commit()
    await logDirectory.commit()
    const reply = await props.client.runAction('save', {})
    if (reply.status === 'error') {
      notice.value = '保存未完成，请按状态栏提示处理。'
    }
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}
</script>

<template>
  <section class="page">
    <header class="page-heading">
      <h1>主页</h1>
      <div class="actions">
        <button class="button" data-action="save" type="button" @click="save">
          保存
        </button>
      </div>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="draftError" class="notice" role="status">{{ draftError }}</p>
    <section class="card">
      <h2 class="card-title">配置摘要</h2>
      <p class="hint">
        输入会按顺序提交给后端确认；保存节奏由后端调度，页面不自行计时。
      </p>
      <NumberInput
        label="最大日志文件数量"
        field="log.max_log_files"
        :model-value="maxFilesText"
        @input="maxFiles.setInput"
        @compositionstart="maxFiles.beginComposition"
        @compositionend="maxFiles.endComposition"
      />
      <RawInput
        label="日志目录"
        field="log.log_directory"
        :model-value="logDirectoryText"
        @input="logDirectory.setInput"
        @compositionstart="logDirectory.beginComposition"
        @compositionend="logDirectory.endComposition"
      />
    </section>
  </section>
</template>
