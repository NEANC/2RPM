<script setup lang="ts">
import { computed, ref } from 'vue'

import type { BridgeClient } from '../bridge/client'
import type { RawValue } from '../bridge/contracts'
import { fieldKey, useDraft } from '../composables/useDraft'

const props = defineProps<{
  client: BridgeClient
  itemId: string
  name: string
  label: string
  secret: boolean
  value: RawValue
}>()

const field = {
  path: ['push', 'push_channel_settings', 'channels', props.name],
  item_id: props.itemId,
}

const draft = useDraft(field, props.client)
const key = fieldKey(field)

const revealed = ref(false)

const isBoolean = computed(
  () => props.name === 'ssl' || (props.name !== 'noip' && typeof props.value === 'boolean'))
const isNumeric = computed(() => !isBoolean.value
  && (['port', 'noip'].includes(props.name) || typeof props.value === 'number'))

const checked = computed(() => draft.value.value === true)

const textValue = computed(() => {
  const value = draft.value.value
  if (value === null || value === undefined) {
    if (props.value === null) {
      return ''
    }
    return typeof props.value === 'boolean' ? '' : String(props.value)
  }
  return typeof value === 'boolean' ? '' : String(value)
})

function onTextInput(event: Event): void {
  draft.setInput((event.target as HTMLInputElement).value)
}

function onTextCompositionEnd(event: CompositionEvent): void {
  draft.endComposition((event.target as HTMLInputElement).value)
}

function onToggle(event: Event): void {
  draft.setInput((event.target as HTMLInputElement).checked)
}
</script>

<template>
  <label v-if="isBoolean" class="switch-row channel-field">
    <span class="field-label">{{ label }}</span>
    <input
      class="switch"
      type="checkbox"
      :data-field="key"
      :checked="checked"
      @change="onToggle"
    />
  </label>

  <label v-else class="field channel-field">
    <span class="field-label">{{ label }}</span>
    <div class="path-input">
      <input
        class="control"
        :type="secret && !revealed ? 'password' : 'text'"
        :inputmode="isNumeric ? 'numeric' : 'text'"
        :data-field="key"
        :value="textValue"
        @input="onTextInput"
        @compositionstart="draft.beginComposition"
        @compositionend="onTextCompositionEnd"
      />
      <button
        v-if="secret"
        class="path-action"
        type="button"
        data-action="toggle_secret"
        :title="revealed ? '隐藏参数' : '显示参数'"
        :aria-label="revealed ? '隐藏参数' : '显示参数'"
        @click.prevent="revealed = !revealed"
      >
        {{ revealed ? '◡' : '◉' }}
      </button>
    </div>
  </label>
  <p v-if="draft.error.value" class="notice" role="alert">{{ draft.error.value }}</p>
</template>
