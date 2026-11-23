<script setup lang="ts">
import { computed, ref } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import { useFieldFocus } from '../composables/useFieldFocus'

const props = defineProps<{
  client: BridgeClient
}>()

interface Preferences {
  theme: 'dark' | 'light'
  auto_save: boolean
}

const notice = ref('')
const root = ref<HTMLElement | null>(null)

const preferences = computed<Preferences>(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  const raw = pageData.preferences as Partial<Preferences> | undefined
  return {
    theme: raw?.theme === 'light' ? 'light' : 'dark',
    auto_save: raw?.auto_save === true,
  }
})

const notices = computed(() => {
  const diagnostics = props.client.state.value?.diagnostics ?? []
  return diagnostics
    .filter((item) => item.kind === 'notice'
      && (item.code === 'auto_save_enabled' || item.code === 'not_persisted'))
    .map((item) => String(item.message ?? ''))
})

async function submit(
  next: Preferences,
  input: HTMLInputElement,
  fallback: boolean,
): Promise<void> {
  notice.value = ''
  try {
    const reply = await props.client.runAction('set_preferences', {
      theme: next.theme,
      auto_save: next.auto_save,
    })
    if (reply.status !== 'ok') {
      input.checked = fallback
      notice.value = '偏好设置未保存，请稍后重试。'
    }
  } catch (cause) {
    input.checked = fallback
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

function onThemeChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const next: Preferences = {
    theme: input.checked ? 'dark' : 'light',
    auto_save: preferences.value.auto_save,
  }
  void submit(next, input, preferences.value.theme === 'dark')
}

function onAutoSaveChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const next: Preferences = {
    theme: preferences.value.theme,
    auto_save: input.checked,
  }
  void submit(next, input, preferences.value.auto_save)
}

useFieldFocus({ page: 'settings', root })
</script>

<template>
  <section ref="root" class="page" data-page-root="settings">
    <header class="page-heading">
      <h1>设置</h1>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <section class="card">
      <h2 class="card-title">外观</h2>
      <label class="switch-row">
        <span>深色模式</span>
        <input
          class="switch"
          type="checkbox"
          data-preference="theme"
          :checked="preferences.theme === 'dark'"
          @change="onThemeChange"
        />
      </label>
    </section>
    <section class="card">
      <h2 class="card-title">编辑与保存</h2>
      <label class="switch-row">
        <span>自动保存</span>
        <input
          class="switch"
          type="checkbox"
          data-preference="auto_save"
          :checked="preferences.auto_save"
          @change="onAutoSaveChange"
        />
      </label>
      <p
        v-for="(item, index) in notices"
        :key="index"
        class="hint"
      >
        {{ item }}
      </p>
    </section>
  </section>
</template>
