<script setup lang="ts">
import { computed, ref } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import { launchMessage } from '../bridge/contracts'
import type { ActionName, StateView } from '../bridge/contracts'
import { issueFieldKey, navigateTo, PAGE_KEYS, type PageKey } from '../shell'

const props = defineProps<{
  client: BridgeClient
}>()

const emit = defineEmits<{
  (event: 'save'): void
  (event: 'resolve-conflict'): void
}>()

interface SummaryPath {
  text: string
  full: string
  saved: boolean
}

interface SummaryMonitor {
  mode: string
  kind: string
  target: string
  max_wait: string
}

interface SummaryList {
  count: number | null
  invalid: boolean
}

interface SummaryEvent {
  key: string
  title: string
  state: string
  capture: string
  reasons: string[]
}

interface SummaryExternal {
  key: string
  title: string
  state: string
}

interface SummaryCounts {
  channels: number | null
  targets: number | null
  enabled_events: number
  capture_satisfied: number
  external_configured: number
}

interface Summary {
  path: SummaryPath
  monitor: SummaryMonitor
  channels: SummaryList
  targets: SummaryList
  events: SummaryEvent[]
  external: SummaryExternal[]
  counts: SummaryCounts
}

interface DiagnosticEntry {
  index: number
  code: string
  message: string
  page: PageKey
  field: string
  hidden: boolean
}

interface ValidationProof {
  revision: number
  document: string
}

const PAGE_TITLES: Record<PageKey, string> = {
  home: '主页',
  monitor: '监视设置',
  screenshot: '截图设置',
  push: '推送设置',
  external: '外部程序设置',
  logs: '日志设置',
  settings: '设置',
}

const KIND_LABELS: Record<string, string> = {
  file: '程序文件',
  task: '计划任务',
  process: '进程名',
  unknown: '未知',
}

const notice = ref('')
const validated = ref<ValidationProof | null>(null)

/** 返回文档身份串，用于区分校验凭据所属的草稿。 */
function documentIdentityOf(value: StateView | null): string {
  const document = value?.document
  return document === undefined
    ? ''
    : `${document.document_id}:${document.generation}`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isPageKey(value: unknown): value is PageKey {
  return typeof value === 'string'
    && (PAGE_KEYS as readonly string[]).includes(value)
}

const state = computed(() => props.client.state.value)
const documentIdentity = computed(() => documentIdentityOf(state.value))
const launchSaving = computed(
  () => state.value?.launch?.phase === 'saving')

const summary = computed<Summary>(() => {
  const pageData = state.value?.page_data ?? {}
  const raw = isRecord(pageData.summary) ? pageData.summary : {}
  const path = isRecord(raw.path) ? raw.path : {}
  const monitor = isRecord(raw.monitor) ? raw.monitor : {}
  const channels = isRecord(raw.channels) ? raw.channels : {}
  const targets = isRecord(raw.targets) ? raw.targets : {}
  const counts = isRecord(raw.counts) ? raw.counts : {}
  return {
    path: {
      text: typeof path.text === 'string' ? path.text : '',
      full: typeof path.full === 'string' ? path.full : '',
      saved: path.saved === true,
    },
    monitor: {
      mode: typeof monitor.mode === 'string' ? monitor.mode : '未选择',
      kind: typeof monitor.kind === 'string' ? monitor.kind : 'unknown',
      target: typeof monitor.target === 'string' ? monitor.target : '待校验',
      max_wait: typeof monitor.max_wait === 'string' ? monitor.max_wait : '待校验',
    },
    channels: {
      count: typeof channels.count === 'number' ? channels.count : null,
      invalid: channels.invalid === true,
    },
    targets: {
      count: typeof targets.count === 'number' ? targets.count : null,
      invalid: targets.invalid === true,
    },
    events: Array.isArray(raw.events)
      ? raw.events.filter(isRecord).map((entry) => ({
        key: String(entry.key ?? ''),
        title: String(entry.title ?? ''),
        state: String(entry.state ?? ''),
        capture: String(entry.capture ?? ''),
        reasons: Array.isArray(entry.reasons)
          ? entry.reasons.map((reason) => String(reason))
          : [],
      }))
      : [],
    external: Array.isArray(raw.external)
      ? raw.external.filter(isRecord).map((entry) => ({
        key: String(entry.key ?? ''),
        title: String(entry.title ?? ''),
        state: String(entry.state ?? ''),
      }))
      : [],
    counts: {
      channels: typeof counts.channels === 'number' ? counts.channels : null,
      targets: typeof counts.targets === 'number' ? counts.targets : null,
      enabled_events: typeof counts.enabled_events === 'number'
        ? counts.enabled_events
        : 0,
      capture_satisfied: typeof counts.capture_satisfied === 'number'
        ? counts.capture_satisfied
        : 0,
      external_configured: typeof counts.external_configured === 'number'
        ? counts.external_configured
        : 0,
    },
  }
})

const kindLabel = computed(
  () => KIND_LABELS[summary.value.monitor.kind] ?? KIND_LABELS.unknown)

const issues = computed<DiagnosticEntry[]>(() => {
  const diagnostics = state.value?.diagnostics ?? []
  return diagnostics
    .filter((item) => item.kind === 'issue')
    .map((item, index) => ({
      index,
      code: String(item.code ?? ''),
      message: String(item.message ?? ''),
      page: isPageKey(item.page) ? item.page : 'home',
      field: issueFieldKey({
        path: Array.isArray(item.path) ? item.path as Array<string | number> : [],
        item_id: typeof item.item_id === 'string' ? item.item_id : null,
      }),
      hidden: item.hidden === true,
    }))
})

const issueGroups = computed(() => PAGE_KEYS
  .map((page) => ({
    page,
    title: PAGE_TITLES[page],
    items: issues.value.filter((issue) => issue.page === page),
  }))
  .filter((group) => group.items.length > 0))

const notices = computed(() => (state.value?.diagnostics ?? [])
  .filter((item) => item.kind === 'notice')
  .map((item, index) => ({
    key: `${String(item.code ?? 'notice')}-${index}`,
    message: String(item.message ?? ''),
  })))

const showNoIssues = computed(() => validated.value !== null
  && validated.value.revision === (state.value?.revision ?? -1)
  && validated.value.document === documentIdentity.value
  && !props.client.hasPendingInput.value
  && issues.value.length === 0)

async function run(name: ActionName): Promise<void> {
  notice.value = ''
  if (name === 'validate') validated.value = null
  if (state.value?.transaction?.kind === 'conflict' && name !== 'validate') {
    emit('resolve-conflict')
    return
  }
  try {
    const reply = await props.client.runAction(name)
    if (reply.status !== 'ok') {
      notice.value = reply.code === 'validation_unavailable'
        ? '' : '操作未完成，请按状态栏提示处理。'
    }
    if (name === 'validate' && reply.status === 'ok') {
      validated.value = {
        revision: reply.state.revision,
        document: documentIdentityOf(reply.state),
      }
    }
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

function jump(entry: DiagnosticEntry): void {
  navigateTo(entry.page, entry.field)
}

/** 请求启动独立 CLI，并按结果码显示安全提示。 */
async function runLaunch(): Promise<void> {
  notice.value = ''
  if (state.value?.transaction?.kind === 'conflict') {
    emit('resolve-conflict')
    return
  }
  try {
    const reply = await props.client.runAction('launch_cli')
    if (reply.status !== 'ok') {
      notice.value = launchMessage(reply.code)
        || '操作未完成，请按状态栏提示处理。'
      return
    }
    notice.value = launchMessage(reply.code)
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

function countText(value: number | null, invalid: boolean): string {
  if (value === null) {
    return invalid ? '列表结构异常' : '未配置'
  }
  return `${value} 个${invalid ? '（含无效项）' : ''}`
}

function eventReason(entry: SummaryEvent): string {
  return entry.reasons.length > 0 ? entry.reasons.join('；') : '条件满足'
}
</script>

<template>
  <section class="page" data-page-root="home">
    <header class="page-heading">
      <h1>主页</h1>
      <div class="actions">
        <button
          class="button"
          type="button"
          data-action="new"
          @click="run('new')"
        >
          新建配置
        </button>
        <button
          class="button"
          type="button"
          data-action="open"
          @click="run('open')"
        >
          打开配置
        </button>
      </div>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>

    <section class="card">
      <div class="card-head">
        <h2 class="card-title">配置摘要</h2>
        <div class="actions">
          <button
            class="button"
            type="button"
            data-action="save"
            :disabled="state?.save_status === 'saving'" @click="notice = ''; emit('save')"
          >
            保存
          </button>
          <button
            class="button button-secondary"
            type="button"
            data-action="save_as"
            @click="run('save_as')"
          >
            另存为
          </button>
        </div>
      </div>
      <div class="summary-row" data-summary="path">
        <span>配置路径</span>
        <span
          class="summary-value"
          :title="summary.path.full || summary.path.text"
        >
          {{ summary.path.text }}
        </span>
      </div>
      <div class="summary-row" data-summary="monitor">
        <span>监视目标</span>
        <span class="summary-value">
          {{ summary.monitor.mode }} · {{ kindLabel }}
          · 目标{{ summary.monitor.target }}
          · 最长等待{{ summary.monitor.max_wait }}
        </span>
      </div>
      <div class="summary-row" data-summary="channels">
        <span>通知通道</span>
        <span class="summary-value">
          {{ countText(summary.channels.count, summary.channels.invalid) }}
        </span>
      </div>
      <div class="summary-row" data-summary="targets">
        <span>截图目标</span>
        <span class="summary-value">
          {{ countText(summary.targets.count, summary.targets.invalid) }}
        </span>
      </div>

      <div class="summary-section" data-summary="events">
        <h3 class="summary-title">通知事件</h3>
        <div
          v-for="entry in summary.events"
          :key="entry.key"
          class="summary-entry"
          :data-event="entry.key"
        >
          <span>{{ entry.title }}</span>
          <span class="summary-value">
            {{ entry.state }} · {{ entry.capture }}
          </span>
        </div>
        <p
          v-for="entry in summary.events.filter((item) => item.reasons.length > 0)"
          :key="`reason-${entry.key}`"
          class="summary-reasons"
        >
          {{ entry.title }}：{{ eventReason(entry) }}
        </p>
      </div>

      <div class="summary-section" data-summary="external">
        <h3 class="summary-title">外部程序</h3>
        <div
          v-for="entry in summary.external"
          :key="entry.key"
          class="summary-entry"
          :data-external="entry.key"
        >
          <span>{{ entry.title }}</span>
          <span class="summary-value">{{ entry.state }}</span>
        </div>
      </div>

      <div class="summary-section" data-summary="counts">
        <h3 class="summary-title">计数</h3>
        <div class="summary-row">
          <span>通知通道</span>
          <span class="summary-value">{{ summary.counts.channels ?? 0 }}</span>
        </div>
        <div class="summary-row">
          <span>截图目标</span>
          <span class="summary-value">{{ summary.counts.targets ?? 0 }}</span>
        </div>
        <div class="summary-row">
          <span>启用事件</span>
          <span class="summary-value">{{ summary.counts.enabled_events }}</span>
        </div>
        <div class="summary-row">
          <span>截图条件满足</span>
          <span class="summary-value">{{ summary.counts.capture_satisfied }}</span>
        </div>
        <div class="summary-row">
          <span>外部程序已配置</span>
          <span class="summary-value">{{ summary.counts.external_configured }}</span>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="card-head">
        <h2 class="card-title">配置检查</h2>
        <div class="actions">
          <button
            class="button"
            type="button"
            data-action="validate"
            @click="run('validate')"
          >
            校验配置
          </button>
        </div>
      </div>
      <p v-if="showNoIssues" class="hint">未发现问题。</p>
      <p v-if="issues.length === 0 && !showNoIssues" class="hint">
        尚未校验当前草稿。
      </p>
      <div
        v-for="group in issueGroups"
        :key="group.page"
        class="diagnostic-group"
        :data-diagnostic-group="group.page"
      >
        <h3 class="diagnostic-group-title">{{ group.title }}</h3>
        <div
          v-for="entry in group.items"
          :key="entry.index"
          class="diagnostic-item"
          :data-diagnostic-index="entry.index"
          :data-page-target="entry.page"
          :data-field-target="entry.field"
          :data-hidden="entry.hidden ? 'true' : 'false'"
        >
          <p class="diagnostic-message">{{ entry.message }}</p>
          <div class="diagnostic-meta">
            <template v-if="entry.hidden">
              <span class="hint">该字段需在 YAML 中编辑。</span>
            </template>
            <template v-else>
              <button
                class="link-button"
                type="button"
                @click="jump(entry)"
              >
                前往设置
              </button>
            </template>
          </div>
        </div>
      </div>
      <div
        v-for="entry in notices"
        :key="entry.key"
        class="diagnostic-notice"
      >
        {{ entry.message }}
      </div>
    </section>

    <section class="card">
      <h2 class="card-title">运行配置</h2>
      <p class="hint">
        启动独立 CLI 进程运行本配置，关闭 GUI 不影响其运行。
      </p>
      <div class="summary-row">
        <span>当前配置</span>
        <span class="summary-value" :title="summary.path.full">
          {{ summary.path.text }}
        </span>
      </div>
      <button
        class="button"
        type="button"
        data-action="launch_cli"
        :disabled="launchSaving"
        @click="runLaunch"
      >
        {{ launchSaving ? '正在保存配置…' : '启动 CLI' }}
      </button>
      <p v-if="launchSaving" class="field-hint">正在保存配置…</p>
    </section>
  </section>
</template>
