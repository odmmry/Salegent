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

export function editCart(skuId: string, method: 'POST' | 'PATCH' | 'DELETE', expectedUnitFen?: number, expectedContentVersion?: number) {
  const params = new URLSearchParams()
  if (expectedUnitFen !== undefined) params.set('expectedUnitFen', String(expectedUnitFen))
  if (expectedContentVersion !== undefined) params.set('expectedContentVersion', String(expectedContentVersion))
  const quote = params.size ? '?' + params : ''
  return request<Cart>('/user/cart/' + encodeURIComponent(skuId) + quote, {
    method, headers: { 'Content-Type': 'application/json' }, body: '{}',
  })
}
