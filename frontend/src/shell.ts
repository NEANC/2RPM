import { ref, type Ref } from 'vue'

export type PageKey =
  | 'home'
  | 'monitor'
  | 'screenshot'
  | 'push'
  | 'external'
  | 'logs'
  | 'settings'

export const PAGE_KEYS: readonly PageKey[] = [
  'home',
  'monitor',
  'screenshot',
  'push',
  'external',
  'logs',
  'settings',
]

export const PAGE_TITLES: Record<PageKey, string> = {
  home: '主页',
  monitor: '监视设置',
  screenshot: '截图设置',
  push: '推送设置',
  external: '外部程序设置',
  logs: '日志设置',
  settings: '设置',
}

export interface FocusRequest {
  page: PageKey
  field: string
}

/** 当前活动页面；页面组件常驻，由外壳用 v-show 切换。 */
export const activePage = ref<PageKey>('home')
/** 诊断定位请求；页面组件据此展开目标卡片并聚焦真实控件。 */
export const focusRequest: Ref<FocusRequest | null> = ref(null)
/** 页面级模态是否打开；打开期间 Ctrl+S 只提示不保存。 */
export const pageModalOpen = ref(false)

/**
 * 切换活动页面，并可附带需要聚焦的呈现字段键。
 *
 * Args:
 *   page: 目标页面。
 *   field: 呈现键；省略时清空定位请求。
 */
export function navigateTo(page: PageKey, field?: string): void {
  activePage.value = page
  focusRequest.value = field === undefined || field === ''
    ? null
    : { page, field }
}

/** 恢复外壳默认状态，供测试在用例之间重置。 */
export function resetShell(): void {
  activePage.value = 'home'
  focusRequest.value = null
  pageModalOpen.value = false
}

/**
 * 把诊断路径转换为界面呈现键，列表下标替换为稳定 item_id。
 *
 * Args:
 *   issue: 含 path 数组与可选 item_id 的诊断项。
 *
 * Returns:
 *   str: 标量为点号路径，列表项形如
 *   ``push.screenshot.targets[ab12].token``。
 */
export function issueFieldKey(issue: {
  path: Array<string | number>
  item_id?: string | null
}): string {
  const itemId = issue.item_id ?? null
  const parts: string[] = []
  let pending: string[] = []
  for (const segment of issue.path) {
    if (typeof segment === 'number') {
      const prefix = pending.join('.')
      parts.push(`${prefix}[${itemId ?? segment}]`)
      pending = []
      continue
    }
    pending.push(segment)
  }
  if (pending.length > 0) {
    parts.push(pending.join('.'))
  }
  return parts.join('.')
}
