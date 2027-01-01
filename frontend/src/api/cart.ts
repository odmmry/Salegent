import { customerRequest } from './customerRequest'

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
  return customerRequest<Cart>('/user/cart', { cache: 'no-store', signal: AbortSignal.timeout(10000) })
}

export function editCart(skuId: string, method: 'POST' | 'PATCH' | 'DELETE', expectedUnitFen?: number, expectedContentVersion?: number, operation?: string) {
  const params = new URLSearchParams()
  if (expectedUnitFen !== undefined) params.set('expectedUnitFen', String(expectedUnitFen))
  if (expectedContentVersion !== undefined) params.set('expectedContentVersion', String(expectedContentVersion))
  const quote = params.size ? '?' + params : ''
  const headers = new Headers({ 'Content-Type': 'application/json' })
  if (method === 'POST' && operation) headers.set('Idempotency-Key', operation)
  return customerRequest<Cart>('/user/cart/' + encodeURIComponent(skuId) + quote, {
    method, signal: AbortSignal.timeout(15000), headers, body: '{}',
  })
}
