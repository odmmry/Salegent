// 一条连接至多保留一个在途请求。计时到读完响应体，每条响应都和本轮基准逐字节核对。
const http = require('node:http')
const {performance} = require('node:perf_hooks')
const [url, workers, duration, warmup] = process.argv.slice(2)
if (!url.startsWith('http://127.0.0.1:')) throw new Error('仅允许本机测试')
const pool = new http.Agent({keepAlive:true, maxSockets:+workers})
const baseline = require('node:fs').readFileSync(process.argv[6])

function fetchOne() {
  return new Promise((resolve,reject) => {
    const req = http.get(url, {agent:pool}, response => {
      let pos = 0
      let valid = response.statusCode === 200
      response.on('data', chunk => {
        if (!chunk.equals(baseline.subarray(pos, pos+chunk.length))) valid = false
        pos += chunk.length
      })
      response.once('end', () => resolve(valid && pos === baseline.length && response.complete))
      response.once('error',reject)
    })
    req.once('error',reject)
    req.setTimeout(15000,()=>req.destroy(new Error('timeout')))
  })
}

async function phase(seconds) {
  const times = []
  let errors = 0, mismatches = 0
  const start = performance.now()
  async function worker() {
    while (performance.now() < start + seconds*1000) {
      const t = performance.now()
      try {
        if (await fetchOne()) times.push(performance.now()-t)
        else mismatches++
      } catch { errors++ }
    }
  }
  await Promise.all(Array.from({length:+workers},worker))
  const wall = (performance.now()-start)/1000
  times.sort((a,b)=>a-b)
  const percentile = p => Number(times[Math.ceil(times.length*p)-1]?.toFixed(3))
  return {n:times.length, errors, mismatches, seconds:+wall.toFixed(3),
          qps:+(times.length/wall).toFixed(2), p50:percentile(.5), p95:percentile(.95), p99:percentile(.99)}
}

async function run() {
  if (+warmup) {
    const pre = await phase(+warmup)
    if (!pre.n || pre.errors || pre.mismatches) throw Error(JSON.stringify(pre))
  }
  // 同一连接池完成预热和正式计时，等待父进程读取起始计数。
  console.log('ready')
  await new Promise(resolve=>process.stdin.once('data',resolve))
  console.log(JSON.stringify(await phase(+duration)))
  pool.destroy()
  process.stdin.pause()
}
run().catch(e=>{ console.error(e);process.exit(1) })
