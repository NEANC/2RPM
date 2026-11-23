<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

export type ReorderListName = 'targets' | 'image_host' | 'channels'

const props = defineProps<{
  items: string[]
  list: ReorderListName
  label: string
}>()

const emit = defineEmits<{
  (event: 'move', itemId: string, offset: -1 | 1): void
  (event: 'delete', itemId: string): void
}>()

const root = ref<HTMLElement | null>(null)
let restoreField: string | null = null
let restoreStart: number | null = null
let restoreEnd: number | null = null

function pad(index: number): string {
  return String(index + 1).padStart(2, '0')
}

/** 在移动前记录列表内获得焦点的字段，排序后按稳定字段回填焦点与选区。 */
function captureFocus(): void {
  const active = document.activeElement
  if (active === null || root.value === null || !root.value.contains(active)) {
    restoreField = null
    return
  }
  restoreField = active.getAttribute('data-field')
  if (active instanceof HTMLInputElement
      || active instanceof HTMLTextAreaElement) {
    restoreStart = active.selectionStart
    restoreEnd = active.selectionEnd
    return
  }
  restoreStart = null
  restoreEnd = null
}

function move(itemId: string, offset: -1 | 1): void {
  captureFocus()
  emit('move', itemId, offset)
}

watch(() => [...props.items], async () => {
  const field = restoreField
  if (field === null) {
    return
  }
  const start = restoreStart
  const end = restoreEnd
  restoreField = null
  restoreStart = null
  restoreEnd = null
  await nextTick()
  const container = root.value
  if (container === null) {
    return
  }
  const target = container.querySelector<HTMLElement>(
    `[data-field="${field}"]`)
  if (target === null) {
    return
  }
  if (document.activeElement !== target) {
    target.focus()
  }
  if (start !== null
      && (target instanceof HTMLInputElement
        || target instanceof HTMLTextAreaElement)) {
    target.setSelectionRange(start, end ?? start)
  }
})
</script>

<template>
  <div
    ref="root"
    class="reorder-list"
    :data-list="list"
    :aria-label="label"
  >
    <div
      v-for="(itemId, index) in items"
      :key="itemId"
      class="reorder-row"
      :data-item-id="itemId"
    >
      <div class="reorder-main">
        <slot v-bind="{ itemId, index }" />
      </div>
      <span class="row-index">{{ pad(index) }}</span>
      <div class="row-actions">
        <button
          class="icon-button"
          type="button"
          data-action="list_move"
          data-move="up"
          title="上移"
          aria-label="上移"
          :disabled="index === 0"
          @click="move(itemId, -1)"
        >
          ↑
        </button>
        <button
          class="icon-button"
          type="button"
          data-action="list_move"
          data-move="down"
          title="下移"
          aria-label="下移"
          :disabled="index === items.length - 1"
          @click="move(itemId, 1)"
        >
          ↓
        </button>
        <button
          class="icon-button icon-danger"
          type="button"
          data-action="list_delete"
          title="删除"
          aria-label="删除"
          @click="emit('delete', itemId)"
        >
          ×
        </button>
      </div>
    </div>
  </div>
</template>
