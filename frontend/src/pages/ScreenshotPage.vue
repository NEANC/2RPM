<script setup lang="ts">
import { computed, ref } from 'vue'

import { BridgeError, type BridgeClient } from '../bridge/client'
import type { ActionName, RawValue } from '../bridge/contracts'
import ImageHostRow from '../components/ImageHostRow.vue'
import RawInput from '../components/RawInput.vue'
import ReorderList from '../components/ReorderList.vue'
import TargetRow from '../components/TargetRow.vue'
import { useFieldFocus } from '../composables/useFieldFocus'
import { useDraft, type Draft } from '../composables/useDraft'
import { openTest } from '../test-flow'

const props = defineProps<{
  client: BridgeClient
}>()

const TARGET_KEY = 'push.screenshot.targets'
const IMAGE_HOST_KEY = 'push.screenshot.image_host'
const CONFLICT_MESSAGE = '无法同步截图引用，本次未修改'
const FAIL_MESSAGE = '操作未完成，请按状态栏提示处理。'

const notice = ref('')
const root = ref<HTMLElement | null>(null)

const state = computed(() => props.client.state.value)
const rows = computed<Record<string, string[]>>(
  () => state.value?.rows ?? {})
const items = computed<
  Record<string, Record<string, Record<string, RawValue>>>
>(() => state.value?.items ?? {})

const targetIds = computed(() => rows.value[TARGET_KEY] ?? [])
const imageHostIds = computed(() => rows.value[IMAGE_HOST_KEY] ?? [])

const test = computed(() => state.value?.test ?? null)
const testInProgress = computed(() => {
  const stage = test.value?.stage
  return stage === 'preparing'
    || stage === 'running'
    || stage === 'reaping'
})

/** 判断测试入口是否因其他测试占用而禁用；同类结果可恢复时保留可用。 */
function testEntryDisabled(kind: 'capture' | 'upload'): boolean {
  const current = test.value
  if (current === null || !testInProgress.value) {
    return false
  }
  if (current.kind !== kind) {
    return true
  }
  return !(current.active || current.result !== null)
}

const imageHostProviders = computed<string[]>(() => {
  const pageData = props.client.state.value?.page_data ?? {}
  const list = pageData.image_host_providers
  if (!Array.isArray(list)) {
    return []
  }
  return list.filter((item): item is string => typeof item === 'string')
})

const retentionEnabled = useDraft({
  path: ['push', 'screenshot', 'retention', 'enabled'],
  item_id: null,
}, props.client)
const retentionDays = useDraft({
  path: ['push', 'screenshot', 'retention', 'max_days'],
  item_id: null,
}, props.client)

const drafts: Draft[] = [retentionEnabled, retentionDays]

const retentionChecked = computed(
  () => retentionEnabled.value.value === true)
const retentionDaysText = computed(() => {
  const value = retentionDays.value.value
  return typeof value === 'string' ? value : ''
})
const retentionError = computed(
  () => drafts.map((draft) => draft.error.value).find(
    (message) => message !== null) ?? null)

function itemValue(listKey: string, itemId: string, name: string): RawValue {
  return items.value[listKey]?.[itemId]?.[name] ?? null
}

function itemText(
  listKey: string,
  itemId: string,
  name: string,
  fallback: string,
): string {
  const value = itemValue(listKey, itemId, name)
  return typeof value === 'string' ? value : fallback
}

async function runList(
  name: ActionName,
  payload: Record<string, unknown>,
): Promise<void> {
  notice.value = ''
  try {
    const reply = await props.client.runAction(name, payload)
    if (reply.status !== 'ok') {
      notice.value = reply.code === 'list_reference_conflict'
        ? CONFLICT_MESSAGE
        : FAIL_MESSAGE
    }
  } catch (cause) {
    notice.value = cause instanceof BridgeError
      ? cause.message
      : '操作未完成，请稍后重试。'
  }
}

function addTarget(): void {
  void runList('list_add', { list: 'targets' })
}

function moveTarget(itemId: string, offset: -1 | 1): void {
  void runList('list_move', { list: 'targets', item_id: itemId, offset })
}

function deleteTarget(itemId: string): void {
  void runList('list_delete', { list: 'targets', item_id: itemId })
}

function addImageHost(): void {
  void runList('list_add', { list: 'image_host' })
}

function moveImageHost(itemId: string, offset: -1 | 1): void {
  void runList('list_move', { list: 'image_host', item_id: itemId, offset })
}

function deleteImageHost(itemId: string): void {
  void runList('list_delete', { list: 'image_host', item_id: itemId })
}

function onRetentionToggle(event: Event): void {
  retentionEnabled.setInput((event.target as HTMLInputElement).checked)
}

function onRetentionDaysInput(value: string): void {
  retentionDays.setInput(value)
}

useFieldFocus({ page: 'screenshot', root })
</script>

<template>
  <section ref="root" class="page" data-page-root="screenshot">
    <header class="page-heading">
      <h1>截图设置</h1>
      <div class="actions">
        <button
          class="button button-secondary"
          type="button"
          data-action="capture_test"
          :disabled="testEntryDisabled('capture')"
          @click="openTest('capture')"
        >
          截图测试
        </button>
        <button
          class="button button-secondary"
          type="button"
          data-action="upload_test"
          :disabled="testEntryDisabled('upload')"
          @click="openTest('upload')"
        >
          上传测试
        </button>
      </div>
    </header>
    <p class="hint">截图测试不会上传或通知；上传测试会向所选图床发送真实请求。</p>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="retentionError" class="notice" role="status">
      {{ retentionError }}
    </p>

    <section class="card" data-card="targets">
      <div class="card-head">
        <h2 class="card-title">截图目标</h2>
        <div class="card-actions">
          <button
            class="button"
            type="button"
            data-action="list_add"
            @click="addTarget"
          >
            ＋ 添加目标
          </button>
        </div>
      </div>
      <p class="hint">窗口目标可选择标题，ADB 目标可填写设备地址与端口。</p>
      <ReorderList
        :items="targetIds"
        list="targets"
        label="截图目标"
        @move="moveTarget"
        @delete="deleteTarget"
      >
        <template #default="{ itemId }">
          <TargetRow
            :client="client"
            :item-id="itemId"
            :provider="itemText(TARGET_KEY, itemId, 'provider', 'window')"
            :target="itemText(TARGET_KEY, itemId, 'target', '')"
          />
        </template>
      </ReorderList>
      <p v-if="targetIds.length === 0" class="hint">
        尚未添加截图目标。
      </p>
    </section>

    <section class="card" data-card="image_host">
      <div class="card-head">
        <h2 class="card-title">图床</h2>
        <div class="card-actions">
          <button
            class="button"
            type="button"
            data-action="list_add"
            @click="addImageHost"
          >
            ＋ 添加图床
          </button>
        </div>
      </div>
      <p class="hint">凭证默认遮挡，可切换显示；未展示的参数保持原值。</p>
      <ReorderList
        :items="imageHostIds"
        list="image_host"
        label="图床"
        @move="moveImageHost"
        @delete="deleteImageHost"
      >
        <template #default="{ itemId }">
          <ImageHostRow
            :client="client"
            :item-id="itemId"
            :provider="itemText(IMAGE_HOST_KEY, itemId, 'provider', 'beeimg')"
            :token="itemText(IMAGE_HOST_KEY, itemId, 'token', '')"
            :providers="imageHostProviders"
          />
        </template>
      </ReorderList>
      <p v-if="imageHostIds.length === 0" class="hint">
        尚未添加图床。
      </p>
    </section>

    <section class="card" data-card="retention">
      <h2 class="card-title">本地保留</h2>
      <label class="switch-row">
        <span>保留本地截图</span>
        <input
          class="switch"
          type="checkbox"
          data-field="push.screenshot.retention.enabled"
          :checked="retentionChecked"
          @change="onRetentionToggle"
        />
      </label>
      <RawInput
        label="保留天数"
        field="push.screenshot.retention.max_days"
        inputmode="numeric"
        :model-value="retentionDaysText"
        @input="onRetentionDaysInput"
        @compositionstart="retentionDays.beginComposition"
        @compositionend="retentionDays.endComposition"
      />
    </section>
  </section>
</template>
