import type { BridgeTarget } from '../src/bridge/client'
import type { BridgeCommand } from '../src/bridge/contracts'

declare global {
  interface Window {
    __TAURI_INTERNALS__?: BridgeTarget['__TAURI_INTERNALS__']
  }
}

/** 让组件测试也通过 Tauri 的命令名与具名参数访问模拟宿主。 */
export function installHost(api: {
  dispatch(command: BridgeCommand): Promise<unknown>
  poll(afterVersion: number): Promise<unknown>
  preview?(id: string): Promise<unknown>
  choose_image?(context: unknown): Promise<unknown>
}): void {
  window.__TAURI_INTERNALS__ = {
    async invoke(name, args) {
      switch (name) {
        case 'dispatch': return api.dispatch(args.command as BridgeCommand)
        case 'poll': return api.poll(args.afterVersion as number)
        case 'preview': return api.preview?.(args.previewId as string)
        case 'choose_image': return api.choose_image?.(args.context)
        default: throw new Error('未知 Tauri 命令')
      }
    },
  }
}
