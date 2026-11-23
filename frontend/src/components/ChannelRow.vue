<script setup lang="ts">
import { computed, ref } from 'vue'

import type { BridgeClient } from '../bridge/client'
import type { RawValue } from '../bridge/contracts'
import ChannelField from './ChannelField.vue'

interface CatalogField {
  name: string
  required: boolean
  secret: boolean
  label: string
}

interface CatalogEntry {
  provider: string
  label: string
  fields: CatalogField[]
}

const props = defineProps<{
  client: BridgeClient
  itemId: string
  provider: string
  values: Record<string, RawValue>
  catalog: CatalogEntry | null
}>()

const expanded = ref(false)

const label = computed(
  () => props.catalog?.label ?? props.provider)
const fields = computed<CatalogField[]>(
  () => props.catalog?.fields ?? [])

const ready = computed(() => {
  if (props.catalog === null) {
    return false
  }
  return props.catalog.fields
    .filter((entry) => entry.required)
    .every((entry) => {
      const value = props.values[entry.name]
      return value !== null && value !== undefined && value !== ''
    })
})

function toggle(): void {
  expanded.value = !expanded.value
}

function fieldValue(name: string): RawValue {
  const value = props.values[name]
  return value === undefined ? null : value
}

defineExpose({
  expand: () => { expanded.value = true },
})
</script>

<template>
  <div class="channel-row" :data-channel="provider">
    <button
      class="channel-summary"
      type="button"
      data-channel-toggle
      :aria-expanded="expanded"
      @click="toggle"
    >
      <span class="channel-name">{{ label }}</span>
      <span
        class="status-tag"
        :class="ready ? 'tag-ok' : 'tag-missing'"
      >
        {{ ready ? '已配置' : '需要填写参数' }}
      </span>
      <span class="channel-arrow">{{ expanded ? '▾' : '▸' }}</span>
    </button>

    <div v-if="expanded" class="channel-body">
      <ChannelField
        v-for="entry in fields"
        :key="`${provider}-${entry.name}`"
        :client="client"
        :item-id="itemId"
        :name="entry.name"
        :label="entry.label"
        :secret="entry.secret"
        :value="fieldValue(entry.name)"
      />
      <p v-if="fields.length === 0" class="hint">
        该通道没有可编辑参数。
      </p>
    </div>
  </div>
</template>
