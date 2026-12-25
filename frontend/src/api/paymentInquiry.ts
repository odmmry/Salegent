import { request } from '../utils/request'

export const verdictLabels = {
  LOCAL: '商城记录', SINGLE: '平台收款一笔', EXCESS: '平台收款超出应付', NONE: '未查到收款',
  UNAVAILABLE: '平台暂不可用', MISMATCH: '账单待核对', PENDING: '支付核实中',
}
export interface Ticket { ticketId: string; reply: string | null }
export interface PaymentReview {
  orderId: string; verdict: keyof typeof verdictLabels; attempts: number; recorded: number
  dueFen: number; charges: number | null; grossFen: number | null; excessFen: number | null
  refundedFen: number; pendingRefundFen: number; ticket: Ticket | null
}
interface StaffTicket extends Ticket { orderId: string; createdAt: number; snapshot: string }

/** 顾客只指定本人订单。工单附件由 Java 即时核对，不接受网页或模型填写的金额。 */
export function openInquiry(id: string) {
  return request<Ticket>('/user/orders/' + id + '/payment-inquiry', {
    method: 'POST', headers: { 'Content-Type':'application/json' }, body: '{}',
  })
}
const base = '/admin/payment-inquiries'
export async function listInquiries(token: string) {
  const rows = await request<StaffTicket[]>(base, {headers:{'X-Staff-Session':token}, cache:'no-store'})
  return rows.map(row => ({...row, review:JSON.parse(row.snapshot) as PaymentReview}))
}
export function replyInquiry(token: string, id: string, text: string) {
  return request<boolean>(base + '/' + id, {
    method:'PUT', headers:{'X-Staff-Session':token,'Content-Type':'application/json'}, body:JSON.stringify({text}),
  })
}
