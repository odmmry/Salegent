/** 对应 Java 的 Result<T>。网络失败和业务失败都交给页面提供重试入口。 */
interface Result<T> {
  code: number
  msg: string | null
  data: T
}

export class RequestError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch('/api' + path, options)
  const result: Result<T> = await response.json()
  if (!response.ok || result.code !== 1) {
    throw new RequestError(response.status, result.msg || '请求失败')
  }
  return result.data
}
