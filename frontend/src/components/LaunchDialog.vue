<script setup lang="ts">
import { computed } from 'vue'

import type { LaunchChange, LaunchView } from '../bridge/contracts'

const props = defineProps<{
  view: LaunchView
}>()

const emit = defineEmits<{
  (event: 'confirm', choice: string): void
}>()

const OPERATION_LABELS: Record<string, string> = {
  set: '写入',
  delete: '删除',
}

const changes = computed<LaunchChange[]>(() => props.view.changes)

/** 返回安全差异操作的展示文案。 */
function operationLabel(operation: string): string {
  return OPERATION_LABELS[operation] ?? operation
}
</script>

<template>
  <div class="modal-backdrop">
    <div
      class="modal launch-dialog"
      role="dialog"
      aria-modal="true"
      aria-label="规范化配置"
      data-launch-dialog
    >
      <h2 class="modal-title">规范化配置</h2>
      <p class="modal-message">
        启动前需要把配置规范化为当前版本，以下为安全差异摘要。
      </p>
      <ul class="launch-changes">
        <li
          v-for="(change, index) in changes"
          :key="`${change.path}-${index}`"
          class="launch-change"
          data-launch-change
        >
          <span class="launch-path">{{ change.path }}</span>
          <span class="launch-operation">
            {{ operationLabel(change.operation) }}
          </span>
          <span class="launch-values">
            {{ change.before }} → {{ change.after }}
          </span>
        </li>
      </ul>
      <div class="modal-actions">
        <button
          class="button button-secondary"
          type="button"
          data-action="cancel_launch"
          @click="emit('confirm', 'cancel')"
        >
          取消
        </button>
        <button
          class="button"
          type="button"
          data-action="confirm_launch"
          @click="emit('confirm', 'confirm')"
        >
          确认
        </button>
      </div>
    </div>
  </div>
</template>
