<script setup lang="ts">
import { ref } from 'vue'

const props = defineProps<{
  modelValue: string
  label: string
  field: string
  disabled?: boolean
}>()

const emit = defineEmits<{
  (event: 'input', value: string): void
  (event: 'compositionstart'): void
  (event: 'compositionend', value: string): void
}>()

const area = ref<HTMLTextAreaElement | null>(null)

function onInput(event: Event): void {
  emit('input', (event.target as HTMLTextAreaElement).value)
}

function onCompositionEnd(event: CompositionEvent): void {
  emit('compositionend', (event.target as HTMLTextAreaElement).value)
}

/**
 * 在光标处插入文本并回填选区。
 *
 * Args:
 *   text: 要插入的文本。
 *
 * Returns:
 *   str: 插入后的完整文本。
 */
function insertAtCursor(text: string): string {
  const element = area.value
  if (element === null) {
    return `${props.modelValue}${text}`
  }
  const start = element.selectionStart ?? element.value.length
  const end = element.selectionEnd ?? start
  const next = element.value.slice(0, start) + text + element.value.slice(end)
  element.value = next
  element.focus()
  const cursor = start + text.length
  element.setSelectionRange(cursor, cursor)
  return next
}

defineExpose({ insertAtCursor })
</script>

<template>
  <label class="field">
    <span class="field-label">{{ label }}</span>
    <textarea
      ref="area"
      class="control textarea"
      :data-field="field"
      :value="modelValue"
      :disabled="disabled"
      @input="onInput"
      @compositionstart="emit('compositionstart')"
      @compositionend="onCompositionEnd"
    />
  </label>
</template>
