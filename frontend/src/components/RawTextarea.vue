<script setup lang="ts">
defineProps<{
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

function onInput(event: Event): void {
  emit('input', (event.target as HTMLTextAreaElement).value)
}

function onCompositionEnd(event: CompositionEvent): void {
  emit('compositionend', (event.target as HTMLTextAreaElement).value)
}
</script>

<template>
  <label class="field">
    <span class="field-label">{{ label }}</span>
    <textarea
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
