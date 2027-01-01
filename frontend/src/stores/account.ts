import { tabSignal } from './tabSignal'
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { currentCustomer, changeAccount, type Customer } from '../api/account'
import { RequestError } from '../utils/request'
import { useCatalog } from './product'

/** 页面只保存公开资料。刷新和切回标签页时，向后端确认浏览器的当前登录身份。 */
export const useAccount = defineStore('account', () => {
  const customer = ref<Customer | null>(null)
  const enabled = ref(false)
  const pending = ref(false)
  const catalog = useCatalog()
  let revision = 0

  function apply(next: Customer | null) {
    if (customer.value?.id !== next?.id) catalog.switchOwner(next?.id)
    customer.value = next
  }

  async function restore() {
    if (pending.value) return
    const current = ++revision
    try {
      const result = await currentCustomer()
      if (revision !== current) return
      enabled.value = true
      apply(result)
    } catch (e) {
      if (revision !== current) return
      enabled.value = !(e instanceof RequestError && e.status === 404)
      apply(null)
    }
  }

  let checkAfterSubmit = false
  const notify = tabSignal('account', () => {
    apply(null)
    if (pending.value) checkAfterSubmit = true
    else void restore()
  })

  async function submit(action: 'login' | 'register' | 'logout', username: string, password: string) {
    revision++
    pending.value = true
    try {
      apply(await changeAccount(action, action === 'logout' ? undefined : { username, password }))
      notify()
    } finally {
      pending.value = false
      if (checkAfterSubmit) {
        checkAfterSubmit = false
        await restore()
      }
    }
  }
  return { customer, enabled, pending, restore, submit }
})
