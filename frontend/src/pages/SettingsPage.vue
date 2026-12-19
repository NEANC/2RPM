<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import { useFieldFocus } from '../composables/useFieldFocus'

const props = defineProps<{
  client: BridgeClient
}>()

interface Preferences {
  theme: 'dark' | 'light'
  auto_save: boolean
  allow_prerelease: boolean
}

interface UpdateComponentView {
  current: string | null
  candidate: string | null
}

interface UpdateConfirmationItem {
  component: string
  current: string | null
  candidate: string | null
}

interface UpdateConfirmation {
  components: UpdateConfirmationItem[]
  restart_gui: boolean
}

interface UpdateProgressView {
  component: string
  completed_bytes: number
  total_bytes: number | null
}

interface UpdateErrorView {
  code: string
  message: string
}

interface UpdateView {
  package_kind?: 'installed' | 'portable' | null
  check_enabled?: boolean
  install_enabled?: boolean
  generation: number
  plan_id: string | null
  phase: string
  components: Record<string, UpdateComponentView>
  confirmation: UpdateConfirmation | null
  cancellable: boolean
  error: UpdateErrorView | null
  progress: UpdateProgressView | null
  recovery: Record<string, unknown> | null
}

type ComponentName = 'gui' | 'cli'
type UpdateAction =
  | 'check_updates'
  | 'prepare_update'
  | 'confirm_update'
  | 'cancel_update'

const COMPONENT_NAMES: readonly ComponentName[] = ['gui', 'cli']
const BUSY_PHASES = [
  'checking',
  'revalidating',
  'downloading',
  'verifying',
  'installing',
  'installed',
  'cancelling',
]
const CANCELLABLE_PHASES = [
  'confirming',
  'revalidating',
  'downloading',
  'verifying',
  'ready',
]

const UPDATE_MESSAGES: Record<string, string> = {
  busy: '请先完成当前操作或结束测试，再继续更新。',
  package_busy: '请先关闭同一目录下正在运行的 CLI 和其他配置窗口，再确认安装。',
  unsaved_changes: '请先保存或放弃配置修改，再确认安装。',
  managed_directory: '升级会替换 current 目录，请先将配置另存到该目录之外。',
  conflict: '磁盘配置已改变，请先处理冲突。',
  stale_generation: '更新状态已变化，请重新检查。',
  no_candidate: '所选组件没有可用更新。',
  invalid_command: '操作无效，请重试。',
  not_cancellable: '当前无法取消更新。',
  no_plan: '更新计划已失效，请重新检查。',
  install_failed: '安装未能完成，请稍后重试。',
  install_disabled: '自动安装尚未启用，请稍后手动更新。',
  install_rolled_back: '安装未能完成，已恢复旧版本。',
  install_recovery_required: '安装恢复未完成，请稍后重试或联系支持。',
}

const INSTALL_FAILURE_CODES = [
  'install_failed',
  'install_rolled_back',
  'install_recovery_required',
]

const notice = ref('')
const root = ref<HTMLElement | null>(null)
const selected = ref<Record<ComponentName, boolean>>({ gui: false, cli: false })
const restartGui = ref(true)

const preferences = computed<Preferences>(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  const raw = pageData.preferences as Partial<Preferences> | undefined
  return {
    theme: raw?.theme === 'light' ? 'light' : 'dark',
    auto_save: raw?.auto_save === true,
    allow_prerelease: raw?.allow_prerelease === true,
  }
})

const notices = computed(() => {
  const diagnostics = props.client.state.value?.diagnostics ?? []
  return diagnostics
    .filter((item) => item.kind === 'notice'
      && (item.code === 'auto_save_enabled' || item.code === 'not_persisted'))
    .map((item) => String(item.message ?? ''))
})

const update = computed<UpdateView | null>(() => {
  const raw = props.client.state.value?.update
  if (raw === null || raw === undefined) {
    return null
  }
  return raw as unknown as UpdateView
})

const updatePhase = computed(() => update.value?.phase ?? 'idle')
const confirmation = computed(() => update.value?.confirmation ?? null)
const progress = computed(() => update.value?.progress ?? null)
const updateError = computed(() => update.value?.error ?? null)
const installFailed = computed(() => INSTALL_FAILURE_CODES.includes(
  updateError.value?.code ?? ''))

const bundled = computed(() => Boolean(update.value?.package_kind))
const checkEnabled = computed(() => update.value?.check_enabled !== false)
const canCheck = computed(() => checkEnabled.value && !BUSY_PHASES.includes(updatePhase.value)
  && !installFailed.value)
const canCancel = computed(() => CANCELLABLE_PHASES.includes(updatePhase.value)
  && update.value?.cancellable === true
  && !installFailed.value)
const selectedList = computed<ComponentName[]>(() => COMPONENT_NAMES.filter(
  (name) => selected.value[name] && componentView(name).candidate !== null,
))
const installEnabled = computed(() => update.value?.install_enabled !== false)
const canSelect = computed(() => installEnabled.value && updatePhase.value === 'available')
const hasCandidate = computed(() => COMPONENT_NAMES.some(
  (name) => componentView(name).candidate !== null))
const canPrepare = computed(() => installEnabled.value && updatePhase.value === 'available'
  && selectedList.value.length > 0
  && !installFailed.value)
const canConfirm = computed(() => installEnabled.value
  && updatePhase.value === (bundled.value ? 'ready' : 'confirming')
  && Boolean(update.value?.plan_id)
  && !installFailed.value)

const showProgress = computed(() => progress.value !== null
  && ['downloading', 'verifying', 'ready'].includes(updatePhase.value))

const progressPercent = computed(() => {
  const current = progress.value
  if (current === null || current.total_bytes === null
      || current.total_bytes <= 0) {
    return 0
  }
  return Math.min(100,
    Math.floor(current.completed_bytes / current.total_bytes * 100))
})

watch(
  [
    () => update.value?.generation ?? 0,
    () => componentView('gui').candidate,
    () => componentView('cli').candidate,
  ],
  () => {
    selected.value = {
      gui: componentView('gui').candidate !== null,
      cli: componentView('cli').candidate !== null,
    }
  },
  { immediate: true },
)

function componentView(name: ComponentName): UpdateComponentView {
  const value = update.value?.components?.[name]
  return value ?? { current: null, candidate: null }
}

/** 进度来自单个完整包，版本列表仍分别标识两端。 */
function componentLabel(name: string): string {
  if (name === 'bundle') return '完整应用'
  return name === 'cli' ? 'CLI' : 'GUI'
}

function updateMessage(code: string): string {
  return UPDATE_MESSAGES[code] ?? '操作未完成，请稍后重试。'
}

async function submit(
  next: Partial<Preferences>,
  input: HTMLInputElement,
  fallback: boolean,
): Promise<void> {
  notice.value = ''
  try {
    const reply = await props.client.runAction('set_preferences', next)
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
  const next: Partial<Preferences> = {
    theme: input.checked ? 'dark' : 'light',
  }
  void submit(next, input, preferences.value.theme === 'dark')
}

function onAutoSaveChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const next: Partial<Preferences> = { auto_save: input.checked }
  void submit(next, input, preferences.value.auto_save)
}

function onPrereleaseChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const next: Partial<Preferences> = { allow_prerelease: input.checked }
  void submit(next, input, preferences.value.allow_prerelease)
}

function onComponentChange(name: ComponentName, event: Event): void {
  const input = event.target as HTMLInputElement
  selected.value = { ...selected.value, [name]: input.checked }
}

function onRestartChange(event: Event): void {
  restartGui.value = (event.target as HTMLInputElement).checked
}

async function runUpdate(
  name: UpdateAction,
  payload: Record<string, unknown>,
): Promise<void> {
  notice.value = ''
  try {
    const reply = await props.client.runAction(name, payload)
    if (reply.status !== 'ok') {
      notice.value = updateMessage(reply.code)
    }
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

/** 仅在用户主动点击时，经宿主打开项目发布页。 */
async function openReleases(): Promise<void> {
  notice.value = ''
  try {
    const reply = await props.client.runAction('open_external', {
      url: 'https://github.com/NEANC/2RPM/releases',
    })
    if (reply.status !== 'ok') notice.value = '无法打开发布页，请检查默认浏览器设置。'
  } catch {
    notice.value = '无法打开发布页，请稍后重试。'
  }
}

function onCheck(): void {
  void runUpdate('check_updates', {})
}

function onPrepare(): void {
  const components = selectedList.value
  void runUpdate('prepare_update', {
    generation: update.value?.generation ?? 0,
    components,
    restart_gui: components.includes('gui') ? restartGui.value : false,
  })
}

function onConfirm(): void {
  void runUpdate('confirm_update', {
    plan_id: update.value?.plan_id ?? '',
    generation: update.value?.generation ?? 0,
  })
}

function onCancel(): void {
  void runUpdate('cancel_update', {
    plan_id: update.value?.plan_id ?? '',
  })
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
      <p class="hint">在任意页面按 Ctrl+S 可保存当前配置。</p>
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
    <section class="card">
      <h2 class="card-title">更新</h2>
      <p v-if="bundled" class="hint">
        {{ update?.package_kind === 'portable' ? '便携版' : '安装版' }} · GUI 和 CLI 将一起更新。
        下载和校验完成后，请保存配置并关闭正在运行的 CLI，再确认安装。
      </p>
      <p v-if="!checkEnabled" class="hint">此版本暂不支持应用内更新。请前往发布页查看新版本。</p>
      <p v-else-if="!installEnabled" class="hint">自动安装未启用。可在发布页下载所需版本。</p>
      <label v-if="checkEnabled" class="switch-row">
        <span>预发布版本</span>
        <input
          class="switch"
          type="checkbox"
          data-preference="allow_prerelease"
          :disabled="BUSY_PHASES.includes(updatePhase)"
          :checked="preferences.allow_prerelease"
          @change="onPrereleaseChange"
        />
      </label>
      <p v-if="checkEnabled" class="hint">开启后会检查预发布候选，只影响本机设置。</p>
      <label
        v-for="name in COMPONENT_NAMES"
        :key="name"
        class="switch-row"
      >
        <span>
          {{ componentLabel(name) }} 当前
          {{ componentView(name).current ?? '未知' }}
          <template v-if="componentView(name).candidate">
            ，可更新至 {{ componentView(name).candidate }}
          </template>
        </span>
        <input
          class="switch"
          type="checkbox"
          v-if="installEnabled && !bundled"
          :data-update-component="name"
          :disabled="!canSelect || componentView(name).candidate === null"
          :checked="selected[name]"
          @change="onComponentChange(name, $event)"
        />
      </label>
      <label v-if="installEnabled" class="switch-row">
        <span>安装完成后重新启动界面</span>
        <input
          class="switch"
          type="checkbox"
          data-update-restart
          :disabled="!canSelect || !selected.gui"
          :checked="restartGui"
          @change="onRestartChange"
        />
      </label>
      <div class="actions">
        <button
          v-if="checkEnabled"
          class="button"
          type="button"
          data-update="check"
          :disabled="!canCheck"
          @click="onCheck"
        >
          检查更新
        </button>
        <button v-if="!installEnabled" class="button button-secondary" type="button"
          data-action="open_releases" @click="openReleases">打开发布页</button>
        <button
          class="button"
          type="button"
          v-if="installEnabled"
          data-update="prepare"
          :disabled="!canPrepare"
          @click="onPrepare"
        >
          {{ bundled ? '下载更新' : '准备更新' }}
        </button>
        <button
          class="button"
          type="button"
          v-if="installEnabled"
          data-update="confirm"
          :disabled="!canConfirm"
          @click="onConfirm"
        >
          {{ bundled ? '确认安装' : '确认更新' }}
        </button>
        <button
          class="button button-secondary"
          type="button"
          v-if="installEnabled"
          data-update="cancel"
          :disabled="!canCancel"
          @click="onCancel"
        >
          取消更新
        </button>
      </div>
      <div class="update-feedback" role="status">
        <p v-if="updatePhase === 'checking'" class="hint">正在检查更新…</p>
        <p v-else-if="updatePhase === 'revalidating'" class="hint">
          正在复核候选…
        </p>
        <p v-else-if="updatePhase === 'cancelling'" class="hint">
          正在取消，传输结束后将丢弃本次安装计划。
        </p>
        <p
          v-else-if="updatePhase === 'installing'"
          class="hint"
          data-update-status="installing"
        >
          正在安装，请稍后重启界面
        </p>
        <p
          v-else-if="updatePhase === 'installed'"
          class="hint"
          data-update-status="installed"
        >
          更新完成，请重新启动相应程序
        </p>
        <p
          v-else-if="updatePhase === 'cancelled'"
          class="hint"
          data-update-status="cancelled"
        >
          已取消更新。
        </p>
        <p
          v-else-if="updatePhase === 'failed'"
          class="hint"
          data-update-status="failed"
        >
          更新未完成：{{ updateError?.message ?? '请稍后重试。' }}
        </p>
        <p
          v-else-if="updatePhase === 'ready'"
          class="hint"
          data-update-status="ready"
        >
          下载完成，等待安装
        </p>
        <p v-else-if="updatePhase === 'available'" class="hint">
          {{ !hasCandidate ? '未发现可用更新。' : bundled
            ? '新版本可用。点击“下载更新”获取完整应用。' : installEnabled
            ? '选择要更新的组件后生成确认摘要。' : '发现可用更新，请按上方版本信息手动更新。' }}
        </p>
      </div>
      <section
        v-if="confirmation"
        class="update-summary"
        data-update-confirmation
      >
        <ul>
          <li
            v-for="item in confirmation.components"
            :key="item.component"
          >
            {{ componentLabel(item.component) }}：{{ item.current ?? '未知' }}
            → {{ item.candidate ?? '未知' }}
          </li>
        </ul>
        <p v-if="bundled" class="hint">
          {{ confirmation.restart_gui
            ? '确认安装后将关闭配置窗口，更新完成后重新打开。'
            : '确认安装后将关闭配置窗口，更新完成后请手动打开。' }}
        </p>
        <p v-else class="hint">
          {{ confirmation.restart_gui
            ? '确认后下载更新，安装完成后重新启动界面。'
            : '确认后下载更新，安装前需关闭程序。' }}
        </p>
      </section>
      <section
        v-if="showProgress && progress"
        class="update-progress"
        data-update-progress
      >
        <div class="update-progress-head">
          <span>{{ componentLabel(progress.component) }} 下载进度</span>
          <span v-if="updatePhase === 'verifying'">正在校验</span>
        </div>
        <template v-if="progress.total_bytes !== null">
          <div class="update-progress-track" role="progressbar" aria-label="下载进度"
            :aria-valuenow="progressPercent">
            <div
              class="update-progress-fill"
              :style="{ width: `${progressPercent}%` }"
            ></div>
          </div>
          <span class="hint">
            {{ progress.completed_bytes }} / {{ progress.total_bytes }} 字节
            （{{ progressPercent }}%）
          </span>
        </template>
        <template v-else>
          <div class="update-progress-track indeterminate">
            <div class="update-progress-fill"></div>
          </div>
          <span class="hint">已下载 {{ progress.completed_bytes }} 字节</span>
        </template>
      </section>
    </section>
  </section>
</template>

<style scoped>
.update-feedback:not(:empty) {
  margin-top: 12px;
}

.update-summary {
  margin: 12px 0;
  color: var(--text-secondary);
  font-size: 13px;
}

.update-summary ul {
  margin: 0 0 6px;
  padding-left: 18px;
}

.update-progress {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 12px;
}

.update-progress-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}

.update-progress-track {
  position: relative;
  height: 6px;
  border-radius: 3px;
  background: var(--surface-alt);
  overflow: hidden;
}

.update-progress-fill {
  height: 100%;
  background: var(--accent);
  transition: width 0.12s ease;
}

.update-progress-track.indeterminate .update-progress-fill {
  width: 40%;
  animation: update-indeterminate 1.2s ease-in-out infinite;
}

@keyframes update-indeterminate {
  from {
    margin-left: -40%;
  }

  to {
    margin-left: 100%;
  }
}
</style>
