// 同一批页面、同一套基准响应，按轮交替先后顺序。不同实例串行压测，避免抢占数据库。
const {counters,fixtures,phase,request,round3}=require('./search_100k.cjs')
const assert=require('node:assert/strict')
const http=require('node:http')

async function compare() {
  const experiment=process.argv[2]
  assert.ok(['pool','metadata','repeat'].includes(experiment))
  const configs=experiment==='pool' ? {base:18183,pool8:18181} : {base:18183,metadata:18182}
  const repeat=experiment==='repeat'
  const cases=repeat ? [['laptop',200],['laptop',100]] : experiment==='pool' ? [['laptop',100]] :
    [['laptop',100],['all',100],['laptop',10],['laptop',200]]
  const pages={all:await fixtures(false,18183),laptop:await fixtures(true,18183,repeat)}
  const arms=Object.entries(configs)
  for(const [,port] of arms) {
    for(const item of [...pages.all,...pages.laptop]) {
      const response=await request(false,item.body,port)
      assert.ok(response.complete && response.code===200 && response.data.equals(item.data))
    }
    const pool=new http.Agent({keepAlive:true,maxSockets:10})
    try {
      const warm=await phase(pool,pages.laptop,10,4,port)
      assert.ok(warm.n && !warm.errors && !warm.mismatches)
    } finally { pool.destroy() }
  }
  for(let r=1;r<=(repeat ? 2 : 4);r++) {
    for(const [kind,clients] of cases) {
      for(const [arm,port] of ([2,3].includes(r) ? [...arms].reverse() : arms)) {
        const pool=new http.Agent({keepAlive:true,maxSockets:clients,maxFreeSockets:clients})
        try {
          const pre=await phase(pool,pages[kind],clients,1.5,port)
          assert.ok(pre.n && !pre.errors && !pre.mismatches,JSON.stringify(pre))
          const before=counters()
          const stats=await phase(pool,pages[kind],clients,repeat ? 20 : 6,port)
          const [selects,examined,timer]=counters().map((v,k)=>v-before[k])
          console.log(JSON.stringify({experiment,round:r,arm,kind,clients,...stats,selects,examined,db_select_ms:round3(timer/1e9)}))
          assert.ok(stats.n && !stats.errors && !stats.mismatches)
        } finally { pool.destroy() }
      }
    }
  }
}
compare().catch(e=>{console.error(e);process.exitCode=1})
