import { request } from '../utils/request'

export interface Price {
  skuId: string
  spuId: string
  spuStatus: number
  skuStatus: number
  spuVersion: number
  skuVersion: number
  name: string
  brand: string
  priceFen: number
  shippingFen: number
  quoteVersion: number
  available: number
}

export function listPrices(token: string) {
  return request<Price[]>('/admin/price/list', { headers: { 'X-Staff-Session': token } })
}

export function updatePrice(token: string, item: Price, price: string) {
  return request<Price>('/admin/price/' + encodeURIComponent(item.skuId), {
    method: 'PUT',
    headers: { 'X-Staff-Session': token, 'Content-Type': 'application/json' },
    body: JSON.stringify({ price, quoteVersion: item.quoteVersion }),
  })
}
