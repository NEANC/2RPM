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
let lastField: string | null = null
let lastStart: number | null = null
let lastEnd: number | null = null

function pad(index: number): string {
  return String(index + 1).padStart(2, '0')
}

/** 记录字段元素及其输入选区，供排序后按稳定字段回填。 */
function recordFocus(element: HTMLElement): void {
  const field = element.getAttribute('data-field')
  if (field === null) {
    return
  }
  lastField = field
  if (element instanceof HTMLInputElement
      || element instanceof HTMLTextAreaElement) {
    lastStart = element.selectionStart
    lastEnd = element.selectionEnd
    return
  }
  lastStart = null
  lastEnd = null
}

/** 列表内字段获得焦点时登记，鼠标点击移动按钮前也能保留原输入。 */
function onFocusIn(event: FocusEvent): void {
  const target = event.target
  if (target instanceof HTMLElement && target.getAttribute('data-field') !== null) {
    recordFocus(target)
  }
}

/**
 * 字段失去焦点时补记选区，避免焦点转到列表内按钮后丢失光标位置。
 *
 * 焦点离开列表后清除记录，防止后续新增/删除行把焦点抢回旧字段。
 */
function onFocusOut(event: FocusEvent): void {
  const target = event.target
  if (!(target instanceof HTMLElement)
      || target.getAttribute('data-field') === null) {
    return
  }
  const next = event.relatedTarget
  if (!(next instanceof Node) || root.value === null
      || !root.value.contains(next)) {
    lastField = null
    lastStart = null
    lastEnd = null
    return
  }
  recordFocus(target)
}

/** 移动前优先读取仍在列表内的字段焦点。 */
function captureFocus(): void {
  const active = document.activeElement
  if (active instanceof HTMLElement
      && root.value !== null
      && root.value.contains(active)
      && active.getAttribute('data-field') !== null) {
    recordFocus(active)
  }
}

function move(itemId: string, offset: -1 | 1): void {
  captureFocus()
  emit('move', itemId, offset)
}

watch(() => [...props.items], async () => {
  const field = lastField
  if (field === null) {
    return
  }
  const start = lastStart
  const end = lastEnd
  lastField = null
  lastStart = null
  lastEnd = null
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
  lastField = null
  lastStart = null
  lastEnd = null
})
</script>

<template>
  <div
    ref="root"
    class="reorder-list"
    :data-list="list"
    :aria-label="label"
    @focusin="onFocusIn"
    @focusout="onFocusOut"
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
          @mousedown.prevent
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
          @mousedown.prevent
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
          @mousedown.prevent
          @click="emit('delete', itemId)"
        >
          ×
        </button>
      </div>
    </div>
  </div>
</template>
