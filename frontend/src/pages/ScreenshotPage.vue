<script setup lang="ts">
import type { BridgeClient } from '../bridge/client'

defineProps<{
  client: BridgeClient
}>()
</script>

<template>
  <section class="page" data-page-root="screenshot">
    <header class="page-heading">
      <h1>截图设置</h1>
    </header>
    <p class="hint">该页面将在后续步骤提供。</p>
  </section>
</template>
