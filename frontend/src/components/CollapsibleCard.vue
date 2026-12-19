<script setup lang="ts">
import { ref } from 'vue'

const props = withDefaults(defineProps<{
  title: string
  defaultOpen?: boolean
}>(), { defaultOpen: true })

const open = ref(props.defaultOpen)

function toggle(): void {
  open.value = !open.value
}

defineExpose({
  expand: () => { open.value = true },
  collapse: () => { open.value = false },
})
</script>

<template>
  <section class="card collapsible-card">
    <header class="card-head">
      <button
        class="collapse-toggle"
        type="button"
        :aria-expanded="open"
        @click="toggle"
      >
        <span class="collapse-arrow">{{ open ? '▾' : '▸' }}</span>
        <span class="collapse-title">{{ title }}</span>
      </button>
      <div class="card-actions">
        <slot name="actions" />
      </div>
    </header>
    <div v-show="open" class="card-body">
      <slot />
    </div>
  </section>
</template>
