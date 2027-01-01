import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import { useAccount } from './account'
import { readCart, editCart, type Cart } from '../api/cart'
import { RequestError } from '../utils/request'

/** 价格、数量和可售合计都使用服务端返回值。切换身份后丢弃上一位顾客的延迟响应。 */
export const useCart = defineStore('cart', () => {
  const account = useAccount()
  const data = ref<Cart>()
  const busy = ref(false)
  const error = ref('')
  const quoteConflict = ref(false)
  let revision = 0

  async function run(method?: 'POST' | 'PATCH' | 'DELETE', sku = '', expectedUnitFen?: number, expectedContentVersion?: number) {
    if (!account.customer || busy.value) return false
    const current = ++revision
    busy.value = true
    error.value = ''
    quoteConflict.value = false
    try {
      const cart = method ? await editCart(sku, method, expectedUnitFen, expectedContentVersion) : await readCart()
      if (revision !== current) return false
      data.value = cart
      return true
    } catch (e) {
      if (revision !== current) return false
      error.value = e instanceof RequestError ? e.message : '请求未完成，请刷新购物车核对数量。'
      quoteConflict.value = method === 'POST' && e instanceof RequestError && e.status === 409
      if (e instanceof RequestError && e.status === 401) await account.restore()
      else if (method && e instanceof RequestError && [404, 409].includes(e.status)) {
        const fresh = await readCart().catch(() => undefined)
        if (revision === current) data.value = fresh
      }
      return false
    } finally {
      if (revision === current) busy.value = false
    }
  }

  watch(() => account.customer?.id, id => {
    revision++
    data.value = undefined
    error.value = ''
    quoteConflict.value = false
    busy.value = false
    if (id) run()
  }, { immediate: true })
  return { data, busy, error, quoteConflict, run }
})
