<script setup lang="ts">
import { computed, ref } from 'vue'

import type { BridgeClient } from '../bridge/client'
import { fieldKey, useDraft } from '../composables/useDraft'

const props = defineProps<{
  client: BridgeClient
  itemId: string
  provider: string
  token: string
  providers: string[]
}>()

const providerField = {
  path: ['push', 'screenshot', 'image_host', 'provider'],
  item_id: props.itemId,
}
const tokenField = {
  path: ['push', 'screenshot', 'image_host', 'token'],
  item_id: props.itemId,
}

const providerDraft = useDraft(providerField, props.client)
const tokenDraft = useDraft(tokenField, props.client)

const providerKey = fieldKey(providerField)
const tokenKey = fieldKey(tokenField)

const revealed = ref(false)

const providerValue = computed(() => {
  const value = providerDraft.value.value
  if (typeof value === 'string' && value !== '') {
    return value
  }
  return props.provider
})

const providerOptions = computed<string[]>(() => {
  const options = [...props.providers]
  const current = providerValue.value
  if (current !== '' && !options.includes(current)) {
    options.push(current)
  }
  return options
})

const tokenValue = computed(() => {
  const value = tokenDraft.value.value
  if (typeof value === 'string') {
    return value
  }
  return tokenDraft.value.value === null ? props.token : ''
})

function onProviderChange(event: Event): void {
  providerDraft.setInput((event.target as HTMLSelectElement).value)
}

function onTokenInput(event: Event): void {
  tokenDraft.setInput((event.target as HTMLInputElement).value)
}

function onTokenCompositionEnd(event: CompositionEvent): void {
  tokenDraft.endComposition((event.target as HTMLInputElement).value)
}

const draftError = computed(
  () => providerDraft.error.value ?? tokenDraft.error.value)
</script>

<template>
  <div class="image-host-row">
    <label class="field field-inline">
      <span class="field-label">图床</span>
      <select
        class="control"
        :data-field="providerKey"
        :value="providerValue"
        @change="onProviderChange"
      >
        <option
          v-for="provider in providerOptions"
          :key="provider"
          :value="provider"
        >
          {{ provider }}
        </option>
      </select>
    </label>

    <label class="field field-grow">
      <span class="field-label">凭证</span>
      <div class="path-input">
        <input
          class="control"
          :type="revealed ? 'text' : 'password'"
          :data-field="tokenKey"
          :value="tokenValue"
          placeholder="访问令牌"
          @input="onTokenInput"
          @compositionstart="tokenDraft.beginComposition"
          @compositionend="onTokenCompositionEnd"
        />
        <button
          class="path-action"
          type="button"
          data-action="toggle_secret"
          :title="revealed ? '隐藏凭证' : '显示凭证'"
          :aria-label="revealed ? '隐藏凭证' : '显示凭证'"
          @click="revealed = !revealed"
        >
          {{ revealed ? '◡' : '◉' }}
        </button>
      </div>
    </label>

    <p v-if="draftError" class="field-hint">{{ draftError }}</p>
  </div>
</template>
