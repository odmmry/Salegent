// 压测固定指向本机独立库的 Java 实例。每个客户端等上一页读完后再发送下一次请求。
const http = require('node:http')
const {execFileSync} = require('node:child_process')
const {performance} = require('node:perf_hooks')
const {resolve} = require('node:path')
const assert = require('node:assert/strict')
process.chdir(resolve(__dirname, '../..'))
const endpoint = port => 'http://127.0.0.1:' + port + '/api/user/product/search'
const sql = query => execFileSync('scripts/mysql-local', ['sql', '-Ns'], {
  input:query, encoding:'utf8', maxBuffer:4*1024*1024
}).trim()
const round3 = n => +n.toFixed(3)

function counters() {
  const row = sql(`SELECT COUNT_STAR,SUM_ROWS_EXAMINED,SUM_TIMER_WAIT FROM
    performance_schema.events_statements_summary_by_user_by_event_name
    WHERE user='sgbench100k' AND event_name='statement/sql/select';`)
  const nums = row.split('\t').map(Number)
  assert.equal(nums.length, 3, '需要本机专用只读用户的 performance_schema 统计')
  return nums
}

function request(agent, body, port=18180) {
  return new Promise((ok, fail) => {
    const q = http.request(endpoint(port), {agent, method:'POST', headers:{
      'Content-Type':'application/json', 'Content-Length':body.length
    }}, res => {
      const chunks = []
      res.on('data', b=>chunks.push(b))
      res.once('error', fail)
      res.once('end', ()=>ok({code:res.statusCode, data:Buffer.concat(chunks), complete:res.complete}))
    })
    q.once('error', fail)
    q.setTimeout(15000, ()=>q.destroy(new Error('timeout')))
    q.end(body)
  })
}

// 独立 SQL 给出基准 SKU 序列。在全部完整页中均匀选取 16 页，不反复只查首页。
async function fixtures(filtered, port=18180, intermediate=false) {
  const query = filtered ? {category:'laptop',budgetFen:800000,
    filters:[{field:'ram_gb',operator:'gte',value:32}]} : {filters:[]}
  const ids = sql(`USE salegent_bench_100k;
    SELECT s.sku_id FROM product_sku s JOIN product p USING(spu_id)
    JOIN inventory i USING(sku_id) JOIN sku_price q USING(sku_id)
    WHERE s.status=1 AND p.status=1 AND i.on_hand>i.reserved
    ${filtered ? "AND p.category_id='laptop' AND q.price_fen+q.shipping_fen<=800000 AND CAST(s.attributes->>'$.ram_gb' AS UNSIGNED)>=32" : ''}
    ORDER BY s.sku_id;`).split('\n')
  assert.equal(ids.length,filtered ? 12009 : 100000)
  const pages = []
  for(let i=intermediate ? 0.5 : 0;i<=15;i++) {
    const start = Math.floor(i*(Math.floor(ids.length/128)-1)/15)*128
    const body = Buffer.from(JSON.stringify({...query,after:ids[start-1]}))
    const {code,data,complete} = await request(false,body,port)
    assert.ok(code===200 && complete)
    const result = JSON.parse(data).data
    const keys = result.groups.flatMap(g=>g.variants.map(v=>v.skuId)).sort()
    assert.deepEqual(keys,ids.slice(start,start+128))
    assert.equal(result.next,keys.at(-1))
    pages.push({body,data})
  }
  return pages
}

async function phase(agent,pages,clients,seconds,port=18180) {
  const times = [], statuses = {}
  let errors=0, mismatches=0, index=0
  const start=performance.now(), end=start+seconds*1000
  async function worker() {
    while(performance.now()<end) {
      const fixture=pages[index++%pages.length]
      const t=performance.now()
      try {
        const r = await request(agent,fixture.body,port)
        const latency=performance.now()-t
        if(r.code!==200 || !r.complete) {
          statuses[r.code]=(statuses[r.code]||0)+1
          errors++
        } else if (!r.data.equals(fixture.data)) mismatches++
        else times.push(latency)
      } catch(e) {
        const reason=e.code || e.message
        statuses[reason]=(statuses[reason]||0)+1
        errors++
      }
    }
  }
  await Promise.all(Array.from({length:clients},worker))
  const wall=(performance.now()-start)/1000
  times.sort((a,b)=>a-b)
  const pct=p=>times.length ? round3(times[Math.ceil(p*times.length)-1]) : null
  return {n:times.length, errors, mismatches, statuses, seconds:round3(wall),
    qps:round3(times.length/wall), p50:pct(.5),p95:pct(.95),p99:pct(.99)}
}

async function run() {
  const pages={all:await fixtures(false),laptop:await fixtures(true)}
  const orders=[[10,50,100,200],[200,100,50,10],[50,10,200,100]]
  for(const [i,order] of orders.entries()) {
    for(const clients of order) {
      for(const kind of (i===1 ? ['laptop','all'] : ['all','laptop'])) {
        const agent=new http.Agent({keepAlive:true,maxSockets:clients,maxFreeSockets:clients})
        try {
          const pre=await phase(agent,pages[kind],clients,2)
          assert.ok(pre.n && !pre.errors && !pre.mismatches, JSON.stringify(pre))
          const before=counters()
          const stats=await phase(agent,pages[kind],clients,8)
          const [selects,examined,timer]=counters().map((v,k)=>v-before[k])
          console.log(JSON.stringify({round:i+1,kind,clients,...stats,selects,examined,db_select_ms:round3(timer/1e9)}))
          if(!stats.n || stats.errors || stats.mismatches) throw new Error('检测到异常响应，暂停增加负载')
        } finally { agent.destroy() }
      }
    }
  }
}
module.exports = {counters,fixtures,phase,request,round3}
if (require.main===module) run().catch(e=>{console.error(e);process.exitCode=1})
