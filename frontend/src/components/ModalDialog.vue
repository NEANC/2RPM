<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

defineEmits<{ (event: 'dismiss'): void }>()
const dialog = ref<HTMLDialogElement | null>(null)

// 使用 WebView2 原生模态层隔离背景交互，并在关闭时将焦点还给触发控件。
onMounted(() => {
  const element = dialog.value!
  if (element.isConnected && element.showModal) {
    element.showModal()
  } else {
    element.open = true
  }
})
onBeforeUnmount(() => dialog.value?.close?.())
</script>

<template>
  <dialog ref="dialog" class="modal" role="dialog" aria-modal="true"
    @cancel.prevent="$emit('dismiss')">
    <slot />
  </dialog>
</template>
