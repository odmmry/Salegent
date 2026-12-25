import { request } from '../utils/request'

export interface CartItem {
  skuId: string
  name: string
  image: string
  specs: string
  quantity: number
  available: number
  unitFen: number
  issue: string | null
}
export interface Cart {
  items: CartItem[]
  count: number
  payableCount: number
  totalFen: number
}

export function readCart() {
  return request<Cart>('/user/cart', { cache: 'no-store' })
}

export function editCart(skuId: string, method: 'POST' | 'PATCH' | 'DELETE', expectedUnitFen?: number) {
  const quote = expectedUnitFen === undefined ? '' : '?expectedUnitFen=' + expectedUnitFen
  return request<Cart>('/user/cart/' + encodeURIComponent(skuId) + quote, {
    method, headers: { 'Content-Type': 'application/json' }, body: '{}',
  })
}
