<script setup lang="ts">
import { computed, ref } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import RawInput from './RawInput.vue'
import RawTextarea from './RawTextarea.vue'
import { fieldKey, useDraft, type Draft } from '../composables/useDraft'

interface VariableOption {
  name: string
  label: string
}

interface PreviewConditions {
  enabled: boolean
  channels: boolean
  references: boolean
  targets: boolean
}

interface PreviewData {
  title: string
  content: string
  error: string
  conditions: PreviewConditions
}

const props = defineProps<{
  client: BridgeClient
  eventKey: string
  title: string
  variables: VariableOption[]
  screenshotVariables: VariableOption[]
}>()

const enableDraft = useDraft({
  path: ['push', 'templates', props.eventKey, 'enable'],
  item_id: null,
}, props.client)
const titleDraft = useDraft({
  path: ['push', 'templates', props.eventKey, 'title'],
  item_id: null,
}, props.client)
const contentDraft = useDraft({
  path: ['push', 'templates', props.eventKey, 'content'],
  item_id: null,
}, props.client)

const enableKey = fieldKey({
  path: ['push', 'templates', props.eventKey, 'enable'],
  item_id: null,
})
const titleKey = fieldKey({
  path: ['push', 'templates', props.eventKey, 'title'],
  item_id: null,
})
const contentKey = fieldKey({
  path: ['push', 'templates', props.eventKey, 'content'],
  item_id: null,
})

const expanded = ref(false)
const previewOpen = ref(false)
const selectedVariable = ref('')
const notice = ref('')
const contentArea = ref<{
  insertAtCursor: (text: string) => string
} | null>(null)

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function textOf(draft: Draft): string {
  const value = draft.value.value
  return typeof value === 'string' ? value : ''
}

const enableValue = computed(() => enableDraft.value.value === true)
const titleText = computed(() => textOf(titleDraft))
const contentText = computed(() => textOf(contentDraft))
const draftError = computed(
  () => enableDraft.error.value
    ?? titleDraft.error.value
    ?? contentDraft.error.value)

const variableOptions = computed<VariableOption[]>(() => {
  const seen = new Set<string>()
  const options: VariableOption[] = []
  for (const entry of [...props.variables, ...props.screenshotVariables]) {
    if (entry.name === '' || seen.has(entry.name)) {
      continue
    }
    seen.add(entry.name)
    options.push(entry)
  }
  return options
})

const preview = computed<PreviewData | null>(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  const value = pageData.preview
  if (!isRecord(value) || value.template_key !== props.eventKey) {
    return null
  }
  const conditions = isRecord(value.conditions) ? value.conditions : {}
  return {
    title: typeof value.title === 'string' ? value.title : '',
    content: typeof value.content === 'string' ? value.content : '',
    error: typeof value.error === 'string' ? value.error : '',
    conditions: {
      enabled: conditions.enabled === true,
      channels: conditions.channels === true,
      references: conditions.references === true,
      targets: conditions.targets === true,
    },
  }
})

const conditionText = computed(() => {
  const conditions = preview.value?.conditions
  if (conditions === undefined) {
    return ''
  }
  if (!conditions.enabled) {
    return '截图被阻止，请检查配置文件'
  }
  const reasons: string[] = []
  if (!conditions.channels) {
    reasons.push('未配置已知推送通道')
  }
  if (!conditions.references) {
    reasons.push('消息缺少有效截图变量引用')
  }
  if (!conditions.targets) {
    reasons.push('未配置有效截图目标')
  }
  return reasons.length === 0 ? '截图条件满足' : reasons.join('；')
})

function onEnable(event: Event): void {
  enableDraft.setInput((event.target as HTMLInputElement).checked)
}

function onTitleInput(value: string): void {
  titleDraft.setInput(value)
}

function onContentInput(value: string): void {
  contentDraft.setInput(value)
}

defineExpose({
  expand: () => { expanded.value = true },
})

function insertVariable(): void {
  const name = selectedVariable.value
  if (name === '') {
    return
  }
  const text = `{${name}}`
  const area = contentArea.value
  const next = area === null
    ? `${contentText.value}${text}`
    : area.insertAtCursor(text)
  contentDraft.setInput(next)
}

async function runPreview(): Promise<void> {
  previewOpen.value = true
  notice.value = ''
  try {
    const reply = await props.client.runAction('preview', {
      template_key: props.eventKey,
    })
    if (reply.status !== 'ok') {
      notice.value = '预览未完成，请检查消息模板或截图配置。'
    }
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '预览未完成，请稍后重试。'
  }
}
</script>

<template>
  <div class="event-row" :data-event="eventKey">
    <div class="event-head">
      <span class="event-name">{{ title }}</span>
      <label class="switch-row event-switch">
        <span class="field-label">启用</span>
        <input
          class="switch"
          type="checkbox"
          :data-field="enableKey"
          :checked="enableValue"
          @change="onEnable"
        />
      </label>
      <button
        class="button button-secondary"
        type="button"
        data-action="edit_message"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{ expanded ? '收起消息' : '编辑消息' }}
      </button>
    </div>

    <div v-show="expanded" class="event-editor">
      <RawInput
        label="标题"
        :field="titleKey"
        :model-value="titleText"
        @input="onTitleInput"
        @compositionstart="titleDraft.beginComposition"
        @compositionend="titleDraft.endComposition"
      />
      <RawTextarea
        ref="contentArea"
        label="正文"
        :field="contentKey"
        :model-value="contentText"
        @input="onContentInput"
        @compositionstart="contentDraft.beginComposition"
        @compositionend="contentDraft.endComposition"
      />
      <div class="variable-bar">
        <select v-model="selectedVariable" aria-label="消息变量" class="control" data-variable-select>
          <option value="">选择变量</option>
          <option
            v-for="entry in variableOptions"
            :key="entry.name"
            :value="entry.name"
          >
            {{ entry.label }}
          </option>
        </select>
        <button
          class="button button-secondary"
          type="button"
          data-action="insert_variable"
          :disabled="selectedVariable === ''"
          @click="insertVariable"
        >
          插入正文
        </button>
        <button
          class="button"
          type="button"
          data-action="preview"
          @click="runPreview"
        >
          预览消息
        </button>
      </div>
      <p class="hint">变量只包含该事件可用项与当前截图变量。</p>

      <p v-if="draftError" class="notice" role="status">{{ draftError }}</p>
      <p v-if="notice" class="notice" role="status">{{ notice }}</p>

      <div v-if="previewOpen" class="preview-panel">
        <template v-if="preview !== null">
          <template v-if="preview.error !== ''">
            <p class="notice" data-preview="error">{{ preview.error }}</p>
          </template>
          <template v-else>
            <div class="preview-row">
              <span>标题</span>
              <span class="preview-value" data-preview="title">
                {{ preview.title }}
              </span>
            </div>
            <div class="preview-row">
              <span>正文</span>
              <span class="preview-value" data-preview="content">
                {{ preview.content }}
              </span>
            </div>
            <div class="preview-row">
              <span>截图条件</span>
              <span class="preview-value" data-preview="conditions">
                {{ conditionText }}
              </span>
            </div>
          </template>
        </template>
        <p v-else class="hint">尚未生成预览。</p>
        <button
          class="link-button"
          type="button"
          data-action="collapse_preview"
          @click="previewOpen = false"
        >
          收起预览
        </button>
      </div>
    </div>
  </div>
</template>
