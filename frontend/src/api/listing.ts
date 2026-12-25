import { request } from '../utils/request'
import type { Storefront } from '../types/product'

export type Target = 'SPU' | 'SKU'

export function getAdminCatalog(token: string) {
  return request<Storefront>('/admin/listing/catalog', { headers: { 'X-Staff-Session': token } })
}

export function setListing(token: string, type: Target, id: string, status: number, version: number) {
  return request<null>('/admin/listing/' + type + '/' + encodeURIComponent(id), {
    method: 'PUT',
    headers: { 'X-Staff-Session': token, 'Content-Type': 'application/json' },
    body: JSON.stringify({ status, version }),
  })
}
