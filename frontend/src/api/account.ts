import { request } from '../utils/request'

export interface Customer { id: number; username: string }

const path = '/user/account/'
export function currentCustomer() {
  return request<Customer | null>(path + 'me', { cache: 'no-store' })
}

export function changeAccount(action: 'login' | 'register' | 'logout', credentials?: {username: string; password: string}) {
  return request<Customer | null>(path + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(credentials ?? {}),
  })
}
