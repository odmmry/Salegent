import { request, RequestError } from '../utils/request'
import { useCheckout } from '../stores/checkout'

export const shipmentLabels = {
  PAID: '已付款 · 待发货', SHIPPING: '仓库打包中', SHIPPED: '已发货',
  IN_TRANSIT: '运输中', DELIVERED: '已签收', COMPLETED: '交易完成',
}
export type Stage = keyof typeof shipmentLabels

export interface Order {
  proposalId: string
  expiresAt: number
  orderId: string | null
  status: 'PENDING_PAYMENT' | 'PAYMENT_VERIFYING' | Stage | 'AFTER_SALE' | 'REFUNDED' | 'CLOSED' | null
  createdAt: number | null
  deadline: number | null
  trackingNo: string | null
  trackingDelayed?: boolean
  events: { status: Stage; time: number }[]
  transactionId: string | null
  hadFailure: boolean
  closeReason: 'TIMEOUT' | 'CUSTOMER' | null
  totalFen: number
  items: { skuId: string; image: string; name: string; specs: string; quantity: number; unitFen: number }[]
}

const base = '/user/orders'
function post(path: string, signal?: AbortSignal) {
  return request<Order>(base + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}', signal,
  })
}

export async function preview() {
  useCheckout().check()
  return post('/preview')
}

// 购物车和对话结算共用同一个入口。请求发出前先留编号，超时、断网或身份失效时保留。
export async function confirmOrder(id: string) {
  const checkout = useCheckout()
  checkout.begin(id)
  try {
    const order = await post('/confirm/' + id, AbortSignal.timeout(15000))
    checkout.finish(id)
    return order
  } catch (e) {
    if (e instanceof RequestError && [404, 409].includes(e.status)) checkout.finish(id)
    throw e
  }
}

export const lookupProposal = (id: string) => request<Order>(base + '/proposals/' + id, {
  cache: 'no-store', signal: AbortSignal.timeout(15000),
})
export const discardProposal = (id: string) => request<null>(base + '/proposals/' + id, {
  method: 'DELETE', signal: AbortSignal.timeout(15000),
})
export const cancelOrder = (orderId: string) => post('/' + orderId + '/cancel')
export const myOrders = () => request<Order[]>(base, { cache: 'no-store' })

export type Scenario = 'SUCCESS' | 'DECLINE' | 'DELAYED' | 'DUPLICATE' | 'LOST' | 'DROP_RESPONSE'
export function pay(orderId: string, requestId: string, scenario: Scenario) {
  return request<string>(base + '/' + orderId + '/payments', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ requestId, scenario }),
  })
}

export function warehouse(token: string) {
  return request<Order[]>('/admin/shipments', { headers: { 'X-Staff-Session': token } })
}
export function advanceShipment(token: string, id: string, stage: Stage) {
  return request<Order>('/admin/shipments/' + id + '/' + stage, {
    method: 'PUT', headers: { 'X-Staff-Session': token },
  })
}
