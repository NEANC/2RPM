<script setup lang="ts">
import RawInput from './RawInput.vue'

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
</script>

<template>
  <RawInput
    :model-value="modelValue"
    :label="label"
    :field="field"
    :disabled="disabled"
    inputmode="numeric"
    @input="emit('input', $event)"
    @compositionstart="emit('compositionstart')"
    @compositionend="emit('compositionend', $event)"
  />
</template>
