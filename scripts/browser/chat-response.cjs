// Playwright 的 response 在收到响应头时就绪。业务状态要读到流的最终回执。
// Chromium 不保证通过 Network.getResponseBody 返回 SSE，由回放代理保留相同的原始响应。
const observed = new WeakMap()
async function chatResponse(response) {
  if (!response.headers()['content-type']?.includes('text/event-stream')) return response
  const request = response.request?.()
  const source = observed.get(request) || response
  const raw = await source.text()
  const last = raw.split(/\r?\n/).filter(line=>line.startsWith('data: ')).at(-1)
  if (!last) throw new Error('缺少聊天回执')
  const event = JSON.parse(last.slice(6))
  if (!['final','error','cancelled'].includes(event.type)) throw new Error('聊天事件流中断')
  const headers = {...response.headers()}
  for (const [name,value] of Object.entries(event.headers || {})) headers[name.toLowerCase()] = value
  return {
    status:()=>event.status ?? (event.type==='final' ? 200 : 204),
    headers:()=>headers,
    json:async()=>event.result ?? {detail:event.detail},
    text:async()=>raw,
    request:()=>request
  }
}
chatResponse.fetch = async (route,options={})=>{
  const response = await route.fetch(options)
  if (route.request().url().endsWith('/agent/chat')) observed.set(route.request(),response)
  return response
}
module.exports = chatResponse
