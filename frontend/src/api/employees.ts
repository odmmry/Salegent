import { request } from '../utils/request'

export const jobs = { OPERATOR: '商品运营', SUPPORT: '售后客服', WAREHOUSE: '仓库人员' }
export const roles = { ADMIN: '超级管理员', ...jobs }
export type Role = keyof typeof roles
export interface Employee {
  id: number
  username: string
  role: Role
  enabled: boolean
}

const path = '/admin/employees'
function write<T>(url: string, token: string, body: object, method = 'POST') {
  return request<T>(path + url, {
    method, body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', ...(token ? {'X-Staff-Session': token} : {'X-Staff-Client': 'web'}) },
  })
}
type Session = { employee: Employee; token: string }
export const restoreStaff = () => request<Session>(path + '/session', {
  headers: { 'X-Staff-Session': 'restore' }, cache: 'no-store',
})
export const changePassword = (token: string, current: string, next: string) =>
  write<boolean>('/password', token, { current, next }, 'PUT')
export const login = (username: string, password: string, remember: boolean) =>
  write<Session>('/login', '', {username, password, remember})
export const logoutStaff = (token: string) => write<boolean>('/logout', token, {})
export const employees = (token: string) =>
  request<Employee[]>(path, { headers: { 'X-Staff-Session': token } })
export const createEmployee = (token: string, username: string, password: string, role: Role) =>
  write<boolean>('', token, {username, password, role})
export const updateEmployee = (token: string, row: Employee) =>
  write<boolean>('/' + row.id, token, {role: row.role, enabled: row.enabled}, 'PUT')
