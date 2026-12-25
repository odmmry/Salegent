import { inject, type InjectionKey } from 'vue'

export type Reference = { kind: 'product' | 'order' | 'cart' | 'refund'; label: string; sku?: string; order_id?: string }
export const assistantKey: InjectionKey<(ref: Reference) => void> = Symbol('assistant')

/** 退出当前业务弹窗后，带着显式引用回到全局助手。 */
export function useAssistant() {
  const open = inject(assistantKey)
  return (event: Event, ref: Reference) => {
    if (!open) return
    const target = event.currentTarget as HTMLElement
    target.closest('dialog')?.close()
    open(ref)
  }
}
