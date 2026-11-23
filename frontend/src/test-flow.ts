import { ref, type Ref } from 'vue'

import type { TestKind } from './bridge/contracts'
import { pageModalOpen } from './shell'

/** 当前请求打开的选择弹窗测试类型；为 null 时关闭。 */
export const requestedKind: Ref<TestKind | null> = ref(null)
/** 已被用户关闭结果弹窗的请求标识；null 表示未关闭。 */
export const dismissedRequestId: Ref<string | null> = ref(null)
/** 通知测试成功的一次性页面提示。 */
export const testNotice = ref('')

/**
 * 打开指定类型的测试选择弹窗。
 *
 * Args:
 *   kind: 截图、上传或通知测试。
 */
export function openTest(kind: TestKind): void {
  requestedKind.value = kind
  dismissedRequestId.value = null
  testNotice.value = ''
  pageModalOpen.value = true
}

/** 关闭测试选择弹窗；页面模态由外壳按仍打开的对话框统一复位。 */
export function closeTest(): void {
  requestedKind.value = null
}

/** 复位测试流程状态，供测试在用例之间清理。 */
export function resetTestFlow(): void {
  requestedKind.value = null
  dismissedRequestId.value = null
  testNotice.value = ''
}
