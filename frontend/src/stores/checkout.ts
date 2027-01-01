import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import { useAccount } from './account'
import { RequestError } from '../utils/request'

/** 同一标签页、同一顾客只保留一笔待核对的提交。报价、订单状态始终由商城返回。 */
export const useCheckout = defineStore('checkout', () => {
  const account = useAccount()
  const pendingId = ref('')
  const key = (owner: number) => 'salegent:checkout:' + owner
  watch(() => account.customer?.id, owner => {
    pendingId.value = ''
    if (!owner) return
    try {
      const id = sessionStorage.getItem(key(owner))
      if (id && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(id)) pendingId.value = id
    } catch { /* 浏览器禁用存储时，仍允许在当前页面核对。 */ }
  }, { immediate: true, flush: 'sync' })

  function check(id?: string) {
    if (pendingId.value && pendingId.value !== id)
      throw new RequestError(409, '请先在购物车核对上次下单结果。')
  }

  function begin(id: string) {
    check(id)
    const owner = account.customer?.id
    if (!owner) throw new RequestError(401, '请先登录')
    pendingId.value = id
    try { sessionStorage.setItem(key(owner), id) } catch { /* 仅在内存中保留 */ }
  }

  function finish(id: string) {
    const owner = account.customer?.id
    if (!owner || pendingId.value !== id) return
    pendingId.value = ''
    try { sessionStorage.removeItem(key(owner)) } catch { /* 再次查询也不会下单 */ }
  }

  return { pendingId, check, begin, finish }
})
