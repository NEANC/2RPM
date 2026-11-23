<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'

import {
  BRIDGE_MISSING_MESSAGE,
  createClient,
  waitForBridge,
  type BridgeClient,
} from './bridge/client'
import type {
  DocumentKey,
  StateView,
  TransactionView,
} from './bridge/contracts'
import ConfirmDialog from './components/ConfirmDialog.vue'
import HomePage from './pages/HomePage.vue'

const SAVE_STATUS_LABELS: Record<string, string> = {
  saved: '已保存',
  dirty: '未保存',
  saving: '保存中',
  failed: '保存失败',
  conflict: '外部冲突',
  unreadable: '磁盘版本未载入',
}

const PAGE_TITLES: Record<string, string> = {
  home: '主页',
  monitor: '监视设置',
  screenshot: '截图设置',
  push: '推送设置',
  external: '外部程序设置',
  logs: '日志设置',
  settings: '设置',
}

const client = shallowRef<BridgeClient | null>(null)
const bridgeMissing = ref(false)
const activePage = ref('home')
const documentLabel = ref('未保存的新配置')
const documentPath = ref('')
const theme = ref<'dark' | 'light'>(resolveTheme())

let pollTimer: ReturnType<typeof setInterval> | null = null
let currentDocument: DocumentKey | null = null
let pendingPath: string | null = null

function resolveTheme(): 'dark' | 'light' {
  if (typeof window !== 'undefined'
      && typeof window.matchMedia === 'function') {
    const media = window.matchMedia('(prefers-color-scheme: light)')
    if (media !== null && media !== undefined) {
      return media.matches ? 'light' : 'dark'
    }
  }
  return 'dark'
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isDocumentKey(value: unknown): value is DocumentKey {
  return isRecord(value)
    && typeof value.document_id === 'string'
    && typeof value.generation === 'number'
}

function asTransaction(
  value: Record<string, unknown> | null,
): TransactionView | null {
  if (value === null
      || typeof value.id !== 'string'
      || typeof value.kind !== 'string'
      || typeof value.phase !== 'string'
      || typeof value.revision !== 'number'
      || !isDocumentKey(value.document)
      || !Array.isArray(value.options)) {
    return null
  }
  return {
    id: value.id,
    kind: value.kind,
    document: value.document,
    revision: value.revision,
    phase: value.phase,
    choice: typeof value.choice === 'string' ? value.choice : null,
    expected_fingerprint: typeof value.expected_fingerprint === 'string'
      ? value.expected_fingerprint
      : null,
    options: value.options.filter(
      (item): item is string => typeof item === 'string'),
    path: typeof value.path === 'string' ? value.path : null,
  }
}

function baseName(path: string): string {
  const segments = path.split(/[\\/]/).filter((segment) => segment !== '')
  return segments.length > 0 ? segments[segments.length - 1] : path
}

function observeDocument(next: StateView): void {
  const transaction = next.transaction
  const path = transaction !== null && typeof transaction.path === 'string'
    ? transaction.path
    : null
  if (path !== null && path !== '') {
    pendingPath = path
  }
  const identity = next.document
  const previous = currentDocument
  if (previous === null) {
    currentDocument = identity
    return
  }
  const changed = previous.document_id !== identity.document_id
    || previous.generation !== identity.generation
  if (changed) {
    currentDocument = identity
    if (pendingPath !== null) {
      documentPath.value = pendingPath
      documentLabel.value = baseName(pendingPath)
      pendingPath = null
    } else {
      documentPath.value = ''
      documentLabel.value = '未保存的新配置'
    }
    return
  }
  if (path === null) {
    pendingPath = null
  }
}

const state = computed<StateView | null>(
  () => client.value?.state.value ?? null)
const pageTitle = computed(() => PAGE_TITLES[activePage.value] ?? '主页')
const statusCode = computed(() => state.value?.save_status ?? 'dirty')
const statusLabel = computed(() => {
  if (statusCode.value === 'saved'
      && (client.value?.hasPendingInput.value ?? false)) {
    return SAVE_STATUS_LABELS.dirty
  }
  return SAVE_STATUS_LABELS[statusCode.value] ?? SAVE_STATUS_LABELS.dirty
})
const transaction = computed<TransactionView | null>(
  () => asTransaction(state.value?.transaction ?? null))
const dialogMessage = computed(() => {
  if (transaction.value?.kind === 'close') {
    return '当前配置有未保存的修改，请选择处理方式。'
  }
  const conflict = state.value?.conflict
  if (conflict !== null && conflict !== undefined
      && typeof conflict.message === 'string') {
    return conflict.message
  }
  return '请选择处理方式。'
})

watch(state, (next) => {
  if (next !== null) {
    observeDocument(next)
  }
}, { immediate: true })

onMounted(async () => {
  const api = await waitForBridge()
  if (api === null) {
    bridgeMissing.value = true
    return
  }
  const created = createClient(api)
  client.value = created
  await created.pollOnce()
  pollTimer = setInterval(() => {
    void created.pollOnce()
  }, 200)
})

onUnmounted(() => {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  client.value?.stopPolling()
})

async function onConfirm(choice: string): Promise<void> {
  const active = transaction.value
  if (active === null || client.value === null) {
    return
  }
  await client.value.confirm(active, choice)
}

async function refresh(): Promise<void> {
  await client.value?.pollOnce()
}

defineExpose({ refresh })
</script>

<template>
  <div class="app" :data-theme="theme">
    <div class="app-shell">
      <aside class="sidebar">
        <div class="sidebar-brand">2RPM</div>
        <button
          class="nav-item"
          :class="{ active: activePage === 'home' }"
          data-page="home"
          type="button"
          @click="activePage = 'home'"
        >
          主页
        </button>
        <div class="nav-group">配置</div>
        <button
          class="nav-item"
          :class="{ active: activePage === 'monitor' }"
          data-page="monitor"
          type="button"
          @click="activePage = 'monitor'"
        >
          监视设置
        </button>
        <button
          class="nav-item"
          :class="{ active: activePage === 'screenshot' }"
          data-page="screenshot"
          type="button"
          @click="activePage = 'screenshot'"
        >
          截图设置
        </button>
        <button
          class="nav-item"
          :class="{ active: activePage === 'push' }"
          data-page="push"
          type="button"
          @click="activePage = 'push'"
        >
          推送设置
        </button>
        <button
          class="nav-item"
          :class="{ active: activePage === 'external' }"
          data-page="external"
          type="button"
          @click="activePage = 'external'"
        >
          外部程序设置
        </button>
        <button
          class="nav-item"
          :class="{ active: activePage === 'logs' }"
          data-page="logs"
          type="button"
          @click="activePage = 'logs'"
        >
          日志设置
        </button>
        <button
          class="nav-item nav-bottom"
          :class="{ active: activePage === 'settings' }"
          data-page="settings"
          type="button"
          @click="activePage = 'settings'"
        >
          设置
        </button>
      </aside>
      <main class="content">
        <HomePage
          v-if="client !== null"
          v-show="activePage === 'home'"
          :client="client"
        />
        <section v-if="activePage !== 'home'" class="page">
          <header class="page-heading">
            <h1>{{ pageTitle }}</h1>
          </header>
          <p class="hint">该页面将在后续版本提供。</p>
        </section>
        <p v-if="bridgeMissing" class="bridge-notice" role="alert">
          {{ BRIDGE_MISSING_MESSAGE }}
        </p>
      </main>
    </div>
    <footer class="status-bar" role="status">
      <span class="status-file" :title="documentPath || undefined">
        {{ documentLabel }}
      </span>
      <span class="status-state" :data-status="statusCode" aria-live="polite">
        {{ statusLabel }}
      </span>
    </footer>
    <ConfirmDialog
      v-if="transaction !== null"
      :transaction="transaction"
      :message="dialogMessage"
      @confirm="onConfirm"
    />
  </div>
</template>
