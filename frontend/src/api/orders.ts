import { request } from '../utils/request'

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
function post(path: string) {
  return request<Order>(base + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
  })
}

export const preview = () => post('/preview')
export const confirmOrder = (proposalId: string) => post('/confirm/' + proposalId)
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
