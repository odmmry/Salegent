// POST 与续订使用同一套 SSE 帧。只把服务端确认的最终回执交给原来的卡片处理逻辑。
type StreamUpdate = {type:'progress';label:string} | {type:'reconnecting'} | {type:'preview';text:string} | {type:'reset'}
type Event = Exclude<StreamUpdate,{type:'reconnecting'}> | {type:'cancelled'} |
  {type:'final';result:{answer:string; adjustment_ttl_ms?:number};trace:string} |
  {type:'error';status:number;detail:string;headers?:Record<string,string>}

export function runUrl(id:string) {
  return '/api/user/agent/runs/' + encodeURIComponent(id)
}

export async function streamChat(id:string, body:string|undefined, signal:AbortSignal,
                                 ready:()=>void, update:(event:StreamUpdate)=>void) {
  let cursor = 0
  let retries = 0
  const accept = {Accept:'text/event-stream'}
  while (true) {
    signal.throwIfAborted()
    try {
      const res = body === undefined
        ? await fetch(runUrl(id)+'/events?after='+cursor, {signal, headers:accept, cache:'no-store'})
        : await fetch('/api/user/agent/chat', {method:'POST', body, signal,
            headers:{...accept, 'Content-Type':'application/json'}})
      // 旧服务的 JSON 回复和建立事件流之前发生的错误仍按原协议处理。
      if (body === undefined && res.status>=500) throw new Error('恢复服务暂不可用')
      if (!res.ok || !res.headers.get('Content-Type')?.startsWith('text/event-stream')) return res
      ready()
      const reader = res.body!.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      try {
        while (true) {
          // 服务端约每 8 秒发送一次心跳。半开连接不会立即抛错，连续漏收后主动续订。
          const timer = setTimeout(()=>{ void reader.cancel().catch(()=>{}) }, 20000)
          const {done, value} = await reader.read().finally(()=>clearTimeout(timer))
          if (done) throw new Error('事件流提前结束')
          buffer += decoder.decode(value,{stream:true})
          const frames = buffer.split(/\r?\n\r?\n/)
          buffer = frames.pop()!
          for (const frame of frames) {
            const lines = frame.split(/\r?\n/)
            const payload = lines.filter(line=>line.startsWith('data:')).map(line=>line.slice(5)).join('\n')
            if (!payload) continue
            const seq = Number(lines.find(line=>line.startsWith('id:'))?.slice(3))
            if (!Number.isSafeInteger(seq) || seq < 1) throw new Error('无效事件位置')
            if (seq <= cursor) continue
            const event:Event = JSON.parse(payload)
            if (event.type==='progress' || event.type==='reset' || event.type==='preview') {
              if (seq !== cursor+1) throw new Error('事件缺失')
              update(event)
              cursor = seq
              continue
            }
            const headers = new Headers()
            const trace = res.headers.get('X-Run-Trace')
            if (trace) headers.set('X-Trace-Id', trace)
            // 已结束的运行会清除草稿，最终快照可以跳过未送达的预览。
            if (event.type==='final') {
              const {adjustment_ttl_ms:ttl, ...result} = event.result
              if (ttl) headers.set('X-Salegent-Selection-TTL-Ms', String(ttl))
              return Response.json(result, {headers})
            }
            if (event.type==='cancelled') return new Response(null, {status:204, headers})
            if (event.type==='error') {
              headers.set('X-Salegent-Run', 'failed')
              for (const [k,v] of Object.entries(event.headers || {})) headers.set(k,v)
              return Response.json({detail:event.detail}, {status:event.status, headers})
            }
            throw new Error('未知的聊天事件')
          }
        }
      } finally {
        void reader.cancel().catch(()=>{})
      }
    } catch (error) {
      if (signal.aborted || retries >= 3) throw error
      // 即使 POST 响应头丢失，也只用原请求号查询，绝不自动重发用户操作。
      body = undefined
      update({type:'reconnecting'})
      await new Promise(resolve=>setTimeout(resolve, 300 * 2**retries++))
    }
  }
}
