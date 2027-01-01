import { tabSignal } from './tabSignal'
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
  const version = ref(0)
  const stale = ref(false)
  let reread = false

  // 旧请求在途时，只合并失效通知，不重放写请求。版本还用于撤下已展示的确认按钮。
  function invalidate() {
    if (!account.customer) return
    version.value++
    stale.value = true
    if (busy.value) reread = true
    else void run()
  }
  const notify = tabSignal('cart', invalidate)
  function orderChanged() {
    notify()
    invalidate()
  }

  async function run(method?: 'POST' | 'PATCH' | 'DELETE', sku = '', expectedUnitFen?: number, expectedContentVersion?: number) {
    if (!account.customer || busy.value) return false
    if (method && stale.value) {
      error.value = '请先刷新购物车核对数量。'
      return false
    }
    const current = ++revision
    busy.value = true
    error.value = ''
    quoteConflict.value = false
    const started = Date.now()
    const operation = method === 'POST' ? crypto.randomUUID?.() : undefined
    const submit = () => method ? editCart(sku, method, expectedUnitFen, expectedContentVersion, operation) : readCart()
    try {
      const cart = await submit().catch(async cause => {
        // 只对同一次加购补发一次。业务拒绝、换号、其他标签已修改或页面长时间挂起均停止。
        if (!operation || (cause instanceof RequestError && ![502,503,504].includes(cause.status))) throw cause
        const wait = cause instanceof RequestError && cause.status === 503 ? 2000 : 350
        await new Promise(resolve => setTimeout(resolve, wait))
        if (revision !== current || reread || Date.now() - started > 30000) throw cause
        return submit()
      })
      if (revision !== current) return false
      if (method) {
        version.value++
        notify()
      }
      if (!reread) {
        data.value = cart
        stale.value = false
      }
      return true
    } catch (e) {
      if (revision !== current) return false
      if (!method) stale.value = true
      if (method && (!(e instanceof RequestError) || e.status >= 500)) {
        stale.value = true
        version.value++
        notify()
      }
      error.value = e instanceof RequestError ? e.message : '请求未完成，请刷新购物车核对数量。'
      quoteConflict.value = method === 'POST' && e instanceof RequestError && e.status === 409
      if (e instanceof RequestError && e.status === 401) await account.restore()
      else if (method && e instanceof RequestError && [404, 409].includes(e.status)) {
        const fresh = await readCart().catch(() => undefined)
        if (revision === current && !reread) {
          data.value = fresh
          stale.value = !fresh
        }
      }
      return false
    } finally {
      if (revision === current) {
        busy.value = false
        if (reread) {
          reread = false
          void run()
        }
      }
    }
  }

  watch(() => account.customer?.id, id => {
    revision++
    version.value++
    reread = stale.value = false
    data.value = undefined
    error.value = ''
    quoteConflict.value = false
    busy.value = false
    if (id) run()
  }, { immediate: true, flush: 'sync' })
  return { data, busy, error, quoteConflict, run, version, stale, orderChanged }
})
