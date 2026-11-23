<script setup lang="ts">
import type { BridgeClient } from '../bridge/client'

defineProps<{
  client: BridgeClient
}>()
</script>

<template>
  <section class="page" data-page-root="push">
    <header class="page-heading">
      <h1>推送设置</h1>
    </header>
    <p class="hint">该页面将在后续步骤提供。</p>
  </section>
</template>
