<script setup lang="ts">
import AppIcon from './AppIcon.vue'

withDefaults(defineProps<{
  modelValue: string
  label: string
  field: string
  hint?: string
  placeholder?: string
  disabled?: boolean
  readonly?: boolean
  showPicker?: boolean
}>(), {
  showPicker: true,
})

const emit = defineEmits<{
  (event: 'input', value: string): void
  (event: 'compositionstart'): void
  (event: 'compositionend', value: string): void
  (event: 'select'): void
  (event: 'clear'): void
}>()

function onInput(event: Event): void {
  emit('input', (event.target as HTMLInputElement).value)
}

function onCompositionEnd(event: CompositionEvent): void {
  emit('compositionend', (event.target as HTMLInputElement).value)
}
</script>

<template>
  <div class="field">
    <span class="field-label">{{ label }}</span>
    <div class="path-input">
      <input
        class="control"
        type="text"
        :aria-label="label"
        :data-field="field"
        :value="modelValue"
        :placeholder="placeholder"
        :readonly="readonly"
        :disabled="disabled"
        @input="onInput"
        @compositionstart="emit('compositionstart')"
        @compositionend="onCompositionEnd"
      />
      <button
        v-if="showPicker && !readonly"
        class="path-action"
        type="button"
        data-action="select_path"
        title="选择路径"
        aria-label="选择路径"
        :disabled="disabled"
        @click="emit('select')"
      >
        <AppIcon name="folder" />
      </button>
      <button
        v-if="!readonly"
        class="path-action"
        type="button"
        data-action="clear_path"
        title="清除"
        aria-label="清除路径"
        :disabled="disabled"
        @click="emit('clear')"
      >
        ×
      </button>
    </div>
    <p v-if="hint" class="field-hint">{{ hint }}</p>
  </div>
</template>
