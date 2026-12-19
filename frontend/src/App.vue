<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'

import {
  BRIDGE_MISSING_MESSAGE,
  BridgeError,
  createClient,
  waitForBridge,
  type BridgeClient,
} from './bridge/client'
import { isDocumentKey, launchMessage } from './bridge/contracts'
import type {
  LaunchChange,
  LaunchView,
  StateView,
  TestChannelResult,
  TestKind,
  TestResultView,
  TestView,
  TransactionView,
} from './bridge/contracts'
import ConfirmDialog from './components/ConfirmDialog.vue'
import LaunchDialog from './components/LaunchDialog.vue'
import TestDialog from './components/TestDialog.vue'
import TestResultDialog from './components/TestResultDialog.vue'
import ExternalPage from './pages/ExternalPage.vue'
import HomePage from './pages/HomePage.vue'
import LogsPage from './pages/LogsPage.vue'
import MonitorPage from './pages/MonitorPage.vue'
import PushPage from './pages/PushPage.vue'
import ScreenshotPage from './pages/ScreenshotPage.vue'
import SettingsPage from './pages/SettingsPage.vue'
import { activePage, pageModalOpen } from './shell'
import {
  closeTest,
  dismissedRequestId,
  requestedKind,
  testNotice,
} from './test-flow'

const TEST_CONFIRM_PHASES = [
  'awaiting_save',
  'awaiting_send',
  'awaiting_path_confirm',
  'awaiting_overwrite',
]

const TEST_MESSAGES: Record<string, string> = {
  awaiting_save: '测试前需要保存当前配置，是否继续？',
  awaiting_send: '该测试会向外部服务发送真实请求，是否继续？',
  awaiting_path_confirm: '将把当前配置保存到所选路径，是否继续？',
  awaiting_overwrite: '目标文件已存在，是否覆盖？',
}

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
const deferredConflict = ref<string | null>(null)
const confirming = ref(false)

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

function asTestKind(value: unknown): TestKind | null {
  if (value === 'capture' || value === 'upload' || value === 'notify') {
    return value
  }
  return null
}

function asTestChannels(value: unknown): TestChannelResult[] {
  if (!Array.isArray(value)) {
    return []
  }
  return value.filter(isRecord).map((entry) => ({
    provider: typeof entry.provider === 'string' ? entry.provider : '',
    status: typeof entry.status === 'string' ? entry.status : '',
    reason: typeof entry.reason === 'string' ? entry.reason : '',
  }))
}

function asTestResult(
  value: Record<string, unknown> | null,
): TestResultView | null {
  if (value === null) {
    return null
  }
  const kind = asTestKind(value.kind)
  if (kind === null || !isDocumentKey(value.document)) {
    return null
  }
  return {
    kind,
    request_id: typeof value.request_id === 'string' ? value.request_id : '',
    document: value.document,
    revision: typeof value.revision === 'number' ? value.revision : 0,
    status: typeof value.status === 'string' ? value.status : '',
    problem: typeof value.problem === 'string' ? value.problem : '',
    solution: typeof value.solution === 'string' ? value.solution : '',
    preview_id: typeof value.preview_id === 'string' ? value.preview_id : null,
    upload_url: typeof value.upload_url === 'string' ? value.upload_url : null,
    channels: asTestChannels(value.channels),
  }
}

function asTestView(
  value: Record<string, unknown> | null,
): TestView | null {
  if (value === null || typeof value.stage !== 'string') {
    return null
  }
  return {
    active: value.active === true,
    stage: value.stage,
    kind: asTestKind(value.kind),
    document: isDocumentKey(value.document) ? value.document : null,
    revision: typeof value.revision === 'number' ? value.revision : 0,
    transaction_id: typeof value.transaction_id === 'string'
      ? value.transaction_id
      : null,
    path: typeof value.path === 'string' ? value.path : null,
    phase: typeof value.phase === 'string' ? value.phase : null,
    options: Array.isArray(value.options)
      ? value.options.filter(
        (item): item is string => typeof item === 'string')
      : [],
    request_id: typeof value.request_id === 'string' ? value.request_id : null,
    result: asTestResult(isRecord(value.result) ? value.result : null),
    visible: value.visible === true,
  }
}

function asLaunchChanges(value: unknown): LaunchChange[] {
  if (!Array.isArray(value)) {
    return []
  }
  return value.filter(isRecord).map((entry) => ({
    path: typeof entry.path === 'string' ? entry.path : '',
    operation: typeof entry.operation === 'string' ? entry.operation : '',
    before: typeof entry.before === 'string' ? entry.before : '',
    after: typeof entry.after === 'string' ? entry.after : '',
  }))
}

function asLaunchView(
  value: Record<string, unknown> | null,
): LaunchView | null {
  if (value === null
      || typeof value.phase !== 'string'
      || typeof value.transaction_id !== 'string'
      || !isDocumentKey(value.document)) {
    return null
  }
  return {
    phase: value.phase,
    transaction_id: value.transaction_id,
    document: value.document,
    revision: typeof value.revision === 'number' ? value.revision : 0,
    options: Array.isArray(value.options)
      ? value.options.filter(
        (item): item is string => typeof item === 'string')
      : [],
    changes: asLaunchChanges(value.changes),
  }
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
const statusCode = computed(() => {
  const status = state.value?.save_status ?? 'dirty'
  return status === 'saved' && client.value?.hasPendingInput.value ? 'dirty' : status
})
const statusLabel = computed(() => SAVE_STATUS_LABELS[statusCode.value] ?? SAVE_STATUS_LABELS.dirty)
const transaction = computed<TransactionView | null>(
  () => asTransaction(state.value?.transaction ?? null))
const conflictKey = computed(() => {
  const current = transaction.value
  return current?.kind === 'conflict'
    ? JSON.stringify([current.id, current.expected_fingerprint, statusCode.value])
    : null
})
const deferred = computed(() => conflictKey.value !== null
  && deferredConflict.value === conflictKey.value)
const dialogMessage = computed(() => {
  const current = transaction.value
  if (current?.phase === 'awaiting_test') return '测试仍在运行。退出将结束当前测试，取消可继续等待结果。'
  if (current?.phase === 'awaiting_overwrite') return '目标文件已存在。覆盖后将替换原有内容。'
  if (current?.phase === 'awaiting_path') return '请在系统文件选择器中选择配置文件。'
  if (current?.path) return '请确认以下配置文件路径。'
  if (current?.kind === 'conflict') {
    const message = state.value?.conflict?.message ?? '暂时无法读取磁盘上的配置文件。'
    return message + ' 重新加载会放弃当前修改。要保留草稿，请另存为其他文件。'
  }
  return '当前配置有未保存的修改，请选择处理方式。'
})

const test = computed<TestView | null>(
  () => asTestView(state.value?.test ?? null))
const launch = computed<LaunchView | null>(
  () => asLaunchView(state.value?.launch ?? null))

const testConfirming = computed<TestView | null>(() => {
  const current = test.value
  if (current === null
      || current.stage !== 'preparing'
      || current.phase === null
      || current.options.length === 0
      || !TEST_CONFIRM_PHASES.includes(current.phase)) {
    return null
  }
  return current
})

const testTransaction = computed<TransactionView | null>(() => {
  const current = testConfirming.value
  if (current === null
      || current.document === null
      || current.transaction_id === null
      || current.phase === null) {
    return null
  }
  return {
    id: current.transaction_id,
    kind: 'test',
    document: current.document,
    revision: current.revision,
    phase: current.phase,
    choice: null,
    expected_fingerprint: null,
    options: [...current.options],
    path: current.path ?? null,
  }
})

const testDialogMessage = computed(() => {
  const phase = testTransaction.value?.phase ?? ''
  return TEST_MESSAGES[phase] ?? '请选择处理方式。'
})

/** 返回当前活动或结果请求的标识，用于区分隐藏与恢复。 */
const currentTestRequestId = computed<string | null>(() => {
  const current = test.value
  if (current === null) {
    return null
  }
  if (current.stage === 'running' || current.stage === 'reaping') {
    return current.request_id
  }
  return current.result?.request_id ?? null
})

const resultDialogVisible = computed(() => {
  const current = test.value
  if (current === null || current.stage === 'preparing') {
    return false
  }
  const captureLike = current.kind === 'capture' || current.kind === 'upload'
  if (current.stage === 'running' || current.stage === 'reaping') {
    return captureLike
  }
  if (!current.visible || current.result === null) {
    return false
  }
  if (captureLike) {
    return true
  }
  return current.kind === 'notify' && current.result.status !== 'success'
})

const resultOpen = computed(() => (
  resultDialogVisible.value
  && currentTestRequestId.value !== dismissedRequestId.value))

const notifySuccessId = computed<string | null>(() => {
  const current = test.value
  if (current === null
      || current.kind !== 'notify'
      || !current.visible
      || current.result === null
      || current.result.status !== 'success') {
    return null
  }
  return current.result.request_id
})

watch(notifySuccessId, (requestId) => {
  if (requestId === null) {
    return
  }
  testNotice.value = '测试消息已发送'
  void hideResult()
})

watch(
  () => requestedKind.value !== null
    || testTransaction.value !== null
    || resultOpen.value
    || launch.value !== null,
  (open) => {
    pageModalOpen.value = open
  },
  { immediate: true },
)

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('2rpm-close-requested', onHostClose)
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
  window.removeEventListener('2rpm-close-requested', onHostClose)
  client.value?.stopPolling()
})

// 切换文档或关闭弹窗后清除仅对上一阶段有效的反馈。
watch(() => state.value?.document.generation, () => { shellNotice.value = '' })
const modalBlockingSave = computed(() =>
  (transaction.value !== null && !deferred.value) || pageModalOpen.value)
watch(modalBlockingSave, (open) => {
  if (!open && shellNotice.value === '请先处理当前对话框') shellNotice.value = ''
})

let closePending = false
let earlyCloseRequested = false

watch(state, (current) => {
  if (current !== null && earlyCloseRequested) {
    earlyCloseRequested = false
    void onHostClose()
  }
})

async function onHostClose(): Promise<void> {
  const active = client.value
  if (active === null || active.state.value === null) {
    earlyCloseRequested = true
    return
  }
  if (closePending) {
    return
  }
  if (transaction.value !== null && !deferred.value) {
    shellNotice.value = '请先处理当前对话框'
    return
  }
  closePending = true
  shellNotice.value = ''
  try {
    const reply = await active.runAction('close')
    if (reply.status !== 'ok') {
      shellNotice.value = '退出未完成，请按状态栏提示处理。'
    }
  } catch (cause) {
    shellNotice.value = cause instanceof BridgeError
      ? cause.message : '操作未完成，请稍后重试。'
  } finally {
    closePending = false
  }
}

const confirmationErrors: Record<string, string> = {
  incomplete: '输入尚未完成，请取消并补全配置后重试。',
  failed: '操作失败，已保留当前草稿。请检查文件和目录权限。',
  conflict: '磁盘文件已变化，请取消并处理外部冲突。',
  test_active: '测试仍在运行，请稍后处理冲突。',
  stale_revision: '草稿已经变化，请重新发起操作。',
}

/** 同一阶段只响应一次选择，暂缓冲突时保留后端事务供恢复。 */
async function answer(active: TransactionView | null, choice: string): Promise<void> {
  if (!active || !client.value || confirming.value) return
  confirming.value = true
  shellNotice.value = ''
  const key = conflictKey.value
  try {
    const reply = await client.value.confirm(active, choice)
    if (reply.status !== 'ok') {
      shellNotice.value = launchMessage(reply.code) || confirmationErrors[reply.code]
        || '操作未完成，请稍后重试。'
    } else if (active.kind === 'conflict' && choice === 'defer') {
      deferredConflict.value = key
    } else if (active.kind === 'test' && choice === 'cancel') {
      closeTest()
    } else if (active.kind === 'launch') {
      shellNotice.value = launchMessage(reply.code)
    }
  } catch (cause) {
    shellNotice.value = cause instanceof BridgeError
      ? cause.message : '操作未完成，请稍后重试。'
  } finally {
    confirming.value = false
  }
}

/** 结果已在本地收起，通知失败时允许从测试入口重新打开。 */
async function hideResult(): Promise<void> {
  try {
    const reply = await client.value?.runAction('hide_result')
    if (reply?.status !== 'ok') shellNotice.value = '未能同步测试结果状态，请从测试入口重试。'
  } catch {
    shellNotice.value = '未能同步测试结果状态，请从测试入口重试。'
  }
}

/** 关闭结果弹窗只隐藏，不取消正在执行的测试。 */
async function onHideResult(): Promise<void> {
  dismissedRequestId.value = currentTestRequestId.value
  await hideResult()
}

/** 处理启动 CLI 的规范化差异确认，并反馈创建结果。 */
async function onLaunchConfirm(choice: string): Promise<void> {
  const view = launch.value
  if (view === null || client.value === null) {
    return
  }
  const transactionView: TransactionView = {
    id: view.transaction_id,
    kind: 'launch',
    document: view.document,
    revision: view.revision,
    phase: view.phase,
    choice: null,
    expected_fingerprint: null,
    options: [...view.options],
    path: null,
  }
  await answer(transactionView, choice)
}

/** 主页和 Ctrl+S 共享保存状态与冲突处理，写入期间不重复排队。 */
async function saveNow(): Promise<void> {
  if (deferred.value) {
    deferredConflict.value = null
    return
  }
  if (statusCode.value === 'saving') return
  if (client.value === null) {
    return
  }
  shellNotice.value = ''
  try {
    const reply = await client.value.runAction('save')
    if (reply.status !== 'ok') {
      shellNotice.value = confirmationErrors[reply.code] || '保存未完成，请检查当前配置和文件权限。'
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
  if (modalBlockingSave.value) {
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
        <div v-if="deferred" class="conflict-banner" role="status">
          <span>{{ statusLabel }}，当前草稿暂时无法覆盖原文件。</span>
          <button class="link-button" type="button" @click="deferredConflict = null">处理冲突</button>
        </div>
        <p v-if="!state && !bridgeMissing" class="hint" role="status">正在连接本地配置服务…</p>
        <p v-if="shellNotice" class="shell-notice" role="status">
          {{ shellNotice }}
        </p>
        <HomePage
          v-if="client !== null && state"
          v-show="activePage === 'home'"
          :client="client"
          @save="saveNow"
          @resolve-conflict="deferredConflict = null"
        />
        <MonitorPage
          v-if="client !== null && state"
          v-show="activePage === 'monitor'"
          :client="client"
        />
        <ScreenshotPage
          v-if="client !== null && state"
          v-show="activePage === 'screenshot'"
          :client="client"
        />
        <PushPage
          v-if="client !== null && state"
          v-show="activePage === 'push'"
          :client="client"
        />
        <ExternalPage
          v-if="client !== null && state"
          v-show="activePage === 'external'"
          :client="client"
        />
        <LogsPage
          v-if="client !== null && state"
          v-show="activePage === 'logs'"
          :client="client"
        />
        <SettingsPage
          v-if="client !== null && state"
          v-show="activePage === 'settings'"
          :client="client"
        />
        <p v-if="bridgeMissing" class="bridge-notice" role="alert">
          {{ BRIDGE_MISSING_MESSAGE }}
        </p>
      </main>
    </div>
    <footer class="status-bar" role="status">
      <span class="status-file" :title="documentPath || undefined" :aria-label="documentPath || documentLabel">
        {{ documentLabel }}
      </span>
      <span class="status-state" :data-status="statusCode" aria-live="polite">
        {{ statusLabel }}
      </span>
    </footer>
    <ConfirmDialog
      v-if="transaction !== null && !deferred"
      :key="transaction.id + transaction.phase"
      :transaction="transaction"
      :message="dialogMessage"
      :error="shellNotice"
      @confirm="answer(transaction, $event)"
    />
    <TestDialog
      v-if="client !== null && requestedKind !== null && !resultOpen"
      :client="client"
      :kind="requestedKind"
    />
    <TestResultDialog
      v-if="client !== null && test !== null && resultOpen"
      :client="client"
      :view="test"
      @close="onHideResult"
    />
    <ConfirmDialog
      v-if="testTransaction !== null"
      :key="testTransaction.id + testTransaction.phase"
      :transaction="testTransaction"
      :message="testDialogMessage"
      :error="shellNotice"
      @confirm="answer(testTransaction, $event)"
    />
    <LaunchDialog
      v-if="launch !== null && launch.phase === 'awaiting_normalize'"
      :view="launch"
      :error="shellNotice"
      @confirm="onLaunchConfirm"
    />
  </div>
</template>
