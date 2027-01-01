import { onScopeDispose } from 'vue'

// 同源标签页只传失效通知。收件方使用自己的会话重新读服务端，消息里不带任何用户数据。
export function tabSignal(topic: 'cart' | 'account', invalidate: () => void) {
  let channel: BroadcastChannel | undefined
  try {
    channel = new BroadcastChannel('salegent:' + topic)
    channel.onmessage = event => { if (event.data === 'invalidate') invalidate() }
  } catch { /* 不支持跨页通信时，仍由后端校验账号、价格与库存。 */ }
  onScopeDispose(() => channel?.close())
  return () => {
    try { channel?.postMessage('invalidate') } catch { /* 通知失败不能改变写操作的结果。 */ }
  }
}
