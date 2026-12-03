<script setup lang="ts">
import { computed } from 'vue'

import type { TransactionView } from '../bridge/contracts'

const props = defineProps<{
  transaction: TransactionView
  message: string
  error?: string
}>()

const emit = defineEmits<{
  (event: 'confirm', choice: string): void
}>()

const CHOICE_LABELS: Record<string, string> = {
  save: '保存',
  discard: '放弃修改',
  cancel: '取消',
  reload: '重新加载磁盘版本',
  save_as: '另存为',
  defer: '稍后处理',
  end_test: '结束测试并退出',
  confirm: '确认',
  send: '确认发送',
  overwrite: '覆盖',
}

const title = computed(() => {
  if (props.transaction.kind === 'close') {
    return '退出确认'
  }
  if (props.transaction.kind === 'conflict') {
    return '外部冲突'
  }
  if (props.transaction.kind === 'test') {
    return '测试确认'
  }
  if (props.transaction.kind === 'launch') {
    return '启动确认'
  }
  return '确认'
})

function labelFor(choice: string): string {
  if (props.transaction.kind === 'close') {
    if (choice === 'save') {
      return '保存并退出'
    }
    if (choice === 'discard') {
      return '放弃修改并退出'
    }
  }
  return CHOICE_LABELS[choice] ?? choice
}
</script>

<template>
  <div class="modal-backdrop">
    <div class="modal" role="dialog" aria-modal="true" :aria-label="title">
      <h2 class="modal-title">{{ title }}</h2>
      <p class="modal-message">{{ message }}</p>
      <p v-if="error" class="modal-message" role="alert">{{ error }}</p>
      <div class="modal-actions">
        <button
          v-for="choice in transaction.options"
          :key="choice"
          class="button"
          type="button"
          @click="emit('confirm', choice)"
        >
          {{ labelFor(choice) }}
        </button>
      </div>
    </div>
  </div>
</template>
