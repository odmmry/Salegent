import { useAccount } from '../stores/account'
import { request, RequestError } from '../utils/request'

// Cookie 在标签页间共享，页面看到的账号可能落后。该请求头只能要求服务器拒绝账号不匹配的请求。
export async function customerRequest<T>(path: string, options?: RequestInit) {
  const id = useAccount().customer?.id
  if (!id) throw new RequestError(401, '请重新核对登录状态')
  const headers = new Headers(options?.headers)
  headers.set('X-Expected-Customer', String(id))
  return request<T>(path, { ...options, headers })
}
