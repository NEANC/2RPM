<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef } from 'vue'

import {
  BRIDGE_MISSING_MESSAGE,
  BridgeError,
  createClient,
  waitForBridge,
  type BridgeClient,
} from './bridge/client'
import { isDocumentKey } from './bridge/contracts'
import type {
  StateView,
  TransactionView,
} from './bridge/contracts'
import ConfirmDialog from './components/ConfirmDialog.vue'
import ExternalPage from './pages/ExternalPage.vue'
import HomePage from './pages/HomePage.vue'
import LogsPage from './pages/LogsPage.vue'
import MonitorPage from './pages/MonitorPage.vue'
import PushPage from './pages/PushPage.vue'
import ScreenshotPage from './pages/ScreenshotPage.vue'
import SettingsPage from './pages/SettingsPage.vue'
import { activePage, pageModalOpen } from './shell'

const SAVE_STATUS_LABELS: Record<string, string> = {
  saved: '已保存',
  dirty: '未保存',
  saving: '保存中',
  failed: '保存失败',
  conflict: '外部冲突',
  unreadable: '磁盘版本未载入',
}

const client = shallowRef<BridgeClient | null>(null)
const bridgeMissing = ref(false)
const configOpen = ref(true)
const shellNotice = ref('')

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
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

const state = computed<StateView | null>(
  () => client.value?.state.value ?? null)
const documentPath = computed(() => state.value?.path ?? '')
const documentLabel = computed(() => (
  documentPath.value === '' ? '未保存的新配置' : baseName(documentPath.value)))
const theme = computed<'dark' | 'light'>(() => {
  const pageData = state.value?.page_data ?? {}
  const preferences = isRecord(pageData.preferences)
    ? pageData.preferences
    : {}
  return preferences.theme === 'light' ? 'light' : 'dark'
})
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

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  const api = await waitForBridge()
  if (api === null) {
    bridgeMissing.value = true
    return
  }
  const created = createClient(api)
  client.value = created
  await created.pollOnce()
  created.startPolling(200)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  client.value?.stopPolling()
})

async function onConfirm(choice: string): Promise<void> {
  const active = transaction.value
  if (active === null || client.value === null) {
    return
  }
  await client.value.confirm(active, choice)
}

async function saveNow(): Promise<void> {
  if (client.value === null) {
    return
  }
  shellNotice.value = ''
  try {
    const reply = await client.value.runAction('save')
    if (reply.status !== 'ok') {
      shellNotice.value = '保存未完成，请按状态栏提示处理。'
    }
  } catch (cause) {
    shellNotice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

function onKeydown(event: KeyboardEvent): void {
  if (!event.ctrlKey || event.altKey || event.shiftKey || event.metaKey
      || event.key.toLowerCase() !== 's') {
    return
  }
  event.preventDefault()
  const active = client.value
  if (active === null) {
    return
  }
  if (active.composing.value) {
    shellNotice.value = '请先完成输入'
    return
  }
  if (transaction.value !== null || pageModalOpen.value) {
    shellNotice.value = '请先处理当前对话框'
    return
  }
  void saveNow()
}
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
        <div class="nav-group-wrap" data-config-group>
          <button
            class="nav-group-toggle"
            type="button"
            :aria-expanded="configOpen"
            @click="configOpen = !configOpen"
          >
            <span class="nav-group-arrow">{{ configOpen ? '▾' : '▸' }}</span>
            配置
          </button>
          <div v-show="configOpen" class="nav-group-items">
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
          </div>
        </div>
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
        <p v-if="shellNotice" class="shell-notice" role="status">
          {{ shellNotice }}
        </p>
        <HomePage
          v-if="client !== null"
          v-show="activePage === 'home'"
          :client="client"
        />
        <MonitorPage
          v-if="client !== null"
          v-show="activePage === 'monitor'"
          :client="client"
        />
        <ScreenshotPage
          v-if="client !== null"
          v-show="activePage === 'screenshot'"
          :client="client"
        />
        <PushPage
          v-if="client !== null"
          v-show="activePage === 'push'"
          :client="client"
        />
        <ExternalPage
          v-if="client !== null"
          v-show="activePage === 'external'"
          :client="client"
        />
        <LogsPage
          v-if="client !== null"
          v-show="activePage === 'logs'"
          :client="client"
        />
        <SettingsPage
          v-if="client !== null"
          v-show="activePage === 'settings'"
          :client="client"
        />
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
