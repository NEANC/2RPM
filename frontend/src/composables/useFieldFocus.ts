import { nextTick, watch, type Ref } from 'vue'

import { focusRequest, type PageKey } from '../shell'

export interface FieldFocusOptions {
  page: PageKey
  root: Ref<HTMLElement | null>
  prepare?: (field: string) => void | Promise<void>
}

/**
 * 消费诊断定位请求：只处理属于本页的请求，先展开再聚焦真实控件。
 *
 * Args:
 *   options.page: 本页的页面键。
 *   options.root: 本页根节点，用于在页面范围内精确匹配字段。
 *   options.prepare: 可选预处理，例如展开卡片或折叠行。
 */
export function useFieldFocus(options: FieldFocusOptions): void {
  watch(focusRequest, async (request) => {
    if (request === null || request.page !== options.page) {
      return
    }
    if (options.prepare !== undefined) {
      await options.prepare(request.field)
    }
    await nextTick()
    const element = options.root.value?.querySelector<HTMLElement>(
      `[data-field="${request.field}"]`)
    element?.focus()
    if (focusRequest.value === request) {
      focusRequest.value = null
    }
  }, { immediate: true })
}
