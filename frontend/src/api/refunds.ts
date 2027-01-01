import { customerRequest } from './customerRequest'
import { request } from '../utils/request'

export const labels = {
  REVIEW: '待商家审核', WAIT_RETURN: '待寄回', RETURNING: '已寄回 · 待验收',
  REFUNDING: '退款处理中', REFUNDED: '已退款', REJECTED: '已驳回或撤销', WAIT_RESHIP: '已验收 · 待补发', RESHIPPED: '已补发 · 待签收', EXCHANGED: '换货完成',
}
export interface Refund {
  orderId: string
  refundId: string
  skuId: string | null
  quantity: number
  reason: string
  amountFen: number
  status: keyof typeof labels
  returnNo: string | null
  receipt: string | null
  exchange: boolean
  replacementNo: string | null
}
export type Decision = 'APPROVE' | 'REJECT' | 'RECEIVE' | 'RESHIP'

export const myRefunds = () => customerRequest<Refund[]>('/user/refunds', { cache: 'no-store' })
export function submitRefund(path: string, data: object) {
  return customerRequest<Refund>('/user/refunds/' + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  })
}
export function listRefunds(token: string) {
  return request<Refund[]>('/admin/refunds', { headers: { 'X-Staff-Session': token } })
}
export function reviewRefund(token: string, r: Refund, decision: Decision) {
  return request<Refund>(['/admin/refunds', r.orderId, r.refundId, decision].join('/'), {
    method: 'PUT', headers: { 'X-Staff-Session': token },
  })
}

export interface RefundOptions {
  orderId: string
  status: string
  mode: 'WHOLE' | 'RETURN' | 'NONE' | 'UNVERIFIED'
  wholeFen: number
  items: {
    skuId: string; name: string; specs: string; unitFen: number
    quantity: number; returnable: number; exchangeable: number; processing: boolean
  }[]
}

export const refundOptions = (id: string) =>
  customerRequest<RefundOptions>('/user/refunds/' + id + '/options', {cache:'no-store'})
