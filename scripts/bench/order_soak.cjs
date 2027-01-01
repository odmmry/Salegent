// Only started by check-order-soak. Each lane owns one real, isolated cart at a time.
const http = require('node:http')
const fs = require('node:fs')
const { execFileSync, spawn } = require('node:child_process')
const { setTimeout: delay } = require('node:timers/promises')
const { once } = require('node:events')
const { randomBytes, randomUUID, createHash } = require('node:crypto')
const assert = require('node:assert/strict')
const [mode, dir, mysql, java, ...ports] = process.argv.slice(2)
assert.match(dir, /^\/tmp\/salegent-soak\.[a-zA-Z0-9]+$/)
assert.equal(ports.length, 3)
assert.equal(new Set(ports).size, 3)
ports.forEach(p => assert.match(p, /^\d+$/))
const keyed = mode.startsWith('keyed-')
const workload = mode.replace(/^keyed-/, '')
const [width, seconds] = { steady:[256,120], control:[512,60], fault:[512,60], long:[512,300], smoke:[48,6] }[workload]
const sql = statement => execFileSync(mysql, ['--defaults-file='+dir+'/client.cnf', '--protocol=socket',
  '--socket='+dir+'/db.sock', '-uroot', '-Ns', 'order_soak', '-e', statement],
  {encoding:'utf8', maxBuffer:128*1024*1024}).trim()
assert.equal(fs.realpathSync(sql('SELECT @@datadir')), fs.realpathSync(dir+'/data'))
const jar = dir + '/backend/salegent-server/target/salegent-server-0.1.0.jar'
const nodes = new Map(), down = new Set()
const agent = new http.Agent({keepAlive:true, maxFreeSockets:width})
const now = () => performance.now()
const round = n => Math.round(n*100)/100
const metrics = { mode, width, seconds, mysql:sql('SELECT VERSION()'), client:process.version, jvms:3, hikariPerJvm:4, compactHikariEnv:true,
  tomcatMaxThreadsPerJvm:Number(process.env.SERVER_TOMCAT_THREADS_MAX),
  cartMapperSha256:createHash('sha256').update(fs.readFileSync(dir+'/backend/salegent-server/src/main/resources/mapper/CartMapper.xml')).digest('hex'),
  sourceSha256:createHash('sha256').update(fs.readFileSync(dir+'/backend/salegent-server/src/main/java/com/salegent/service/impl/OrderServiceImpl.java')).digest('hex'),
  recovery:{}, failures:{}, timeline:[] }
const inc = (m, key) => { m[key] = (m[key] || 0)+1 }
let start, routing = 0, recording = false
const mark = (action, index) => {
  const event = {ms:round(now()-start), action, node:index+1}
  metrics.timeline.push(event)
  console.error(event)
}
function raw(index, path, login, body, timeout=15000, key) {
  return new Promise((resolve,reject) => {
    const headers = {'content-type':'application/json'}
    if (key) headers['Idempotency-Key']=key
    if (login) Object.assign(headers, {cookie:login.cookie, 'X-Expected-Customer':String(login.id)})
    const req = http.request({agent, host:'127.0.0.1', port:ports[index], path:'/api/user/'+path,
      headers, method:body ? 'POST':'GET'}, res => {
      let text = ''
      res.setEncoding('utf8')
      res.on('data', chunk => { text += chunk })
      res.on('error', reject)
      res.on('end', () => {
        try {
          if (res.statusCode!==200) throw Object.assign(new Error(), {code:'http_'+res.statusCode})
          const result = JSON.parse(text)
          if (result.code!==1) throw Object.assign(new Error(), {code:'bad_response'})
          resolve({data:result.data, cookie:res.headers['set-cookie']?.[0]?.split(';')[0]})
        } catch(e) { reject(e) }
      })
    })
    req.setTimeout(timeout, () => req.destroy(Object.assign(new Error(), {code:'timeout'})))
    req.on('error', reject)
    req.end(body && JSON.stringify(body))
  })
}
async function launch(i) {
  const file = dir+'/'+i+'.log'
  const fd = fs.openSync(file,'a')
  const offset = fs.fstatSync(fd).size
  const proc = spawn(java, ['-XX:ActiveProcessorCount=4','-Xmx320m','-jar',jar],
    {env:{...process.env, SERVER_PORT:ports[i], SERVER_ADDRESS:'127.0.0.1'}, stdio:['ignore',fd,fd]})
  fs.closeSync(fd)
  nodes.set(i,proc)
  for (let k=0;k<180;k++) {
    assert.equal(proc.exitCode,null)
    if (fs.readFileSync(file).subarray(offset).includes('Tomcat started on port '+ports[i]+' ')) {
      await raw(i,'product/schema')
      return
    }
    await delay(200)
  }
  throw new Error('JVM startup timed out')
}
function stop() {
  agent.destroy()
  for (const p of nodes.values()) if (p.exitCode===null && !p.signalCode) p.kill('SIGKILL')
}
process.once('exit', stop)
for (const signal of ['SIGINT','SIGTERM']) process.once(signal, () => process.exit(130))

// No access to the fault injector. Quarantine on transport failure and probe before readmission.
let active = true
async function probe(index) {
  while (active && down.has(index)) {
    await delay(750)
    try {
      await raw(index, 'product/schema', null, null, 1500)
      down.delete(index)
      mark('readmitted', index)
    } catch { /* probe is outside the business request count */ }
  }
}
async function killAndRestart() {
  await delay(15000)
  const victim = nodes.get(2)
  const done = once(victim,'exit')
  mark('kill',2)
  assert.ok(victim.kill('SIGKILL'))
  assert.equal((await done)[1], 'SIGKILL')
  await delay(9000)
  mark('start_restart',2)
  await launch(2)
  mark('ready',2)
}
const events = [], completed = new Map(), attempts = new Set(), orders = new Set()
let inflight = 0, peak = 0, confirmations = 0, peakConfirm = 0, last = 0, area = 0, confirmArea = 0
function concurrency(stage, change, time) {
  const t = Math.min(seconds*1000, time-start)
  area += (t-last)*inflight
  confirmArea += (t-last)*confirmations
  last=t
  inflight+=change
  peak=Math.max(peak,inflight)
  if (stage==='confirm' || stage==='resubmit') confirmations+=change
  peakConfirm=Math.max(peakConfirm,confirmations)
}
async function send(user, stage, path, read=false, key) {
  if (down.size===3) throw new Error('all nodes unavailable')
  let i
  do { i = routing++%3 } while (down.has(i))
  const t=now()
  if (recording) concurrency(stage,1,t)
  let result='ok'
  try {
    return (await raw(i,path,user,read ? undefined : {},15000,key)).data
  } catch(e) {
    result = e.code || e.name
    if (recording && ['ECONNREFUSED','ECONNRESET','EPIPE'].includes(result) && !down.has(i)) {
      down.add(i)
      mark('quarantine',i)
      void probe(i)
    }
    throw e
  } finally {
    if (recording) {
      const end=now()
      concurrency(stage,-1,end)
      events.push({stage, node:i, result, ms:end-t, end:end-start})
    }
  }
}
const unknown = e => ['ECONNREFUSED','ECONNRESET','EPIPE','timeout','http_500','http_503'].includes(e.code)
async function purchase(user) {
  const began=now()
  const sku=user.sku
  const key=keyed ? randomUUID() : undefined
  let stage='add'
  try {
    let cart
    try { cart=await send(user,stage,'cart/'+sku,false,key) }
    catch(e) {
      if (!unknown(e)) throw e
      if (key) {
        inc(metrics.recovery,'unknownAdd')
        stage='retryAdd'
        cart=await send(user,stage,'cart/'+sku,false,key)
        inc(metrics.recovery,'sameKeyRetried')
      } else {
        // Never resubmit an unkeyed increment after a transport failure.
        stage='readCart'
        cart=await send(user,stage,'cart',true)
        if (!cart.count) throw Object.assign(new Error(),{code:'no_verified_add'})
        inc(metrics.recovery,'cartObserved')
      }
    }
    assert.equal(cart.items.length,1)
    assert.equal(cart.items[0].skuId,sku)
    assert.equal(cart.items[0].quantity,1)
    stage='preview'
    let proposal
    try { proposal=await send(user,stage,'orders/preview') }
    catch(e) {
      if (!unknown(e)) throw e
      stage='newPreview'
      proposal=await send(user,stage,'orders/preview')
      inc(metrics.recovery,'previewRegenerated')
    }
    const id=proposal.proposalId
    assert.ok(id && !attempts.has(id))
    attempts.add(id)
    assert.equal(proposal.items.length,1)
    assert.equal(proposal.items[0].skuId,sku)
    assert.equal(proposal.totalFen,cart.totalFen)
    stage='confirm'
    let order
    try { order=await send(user,stage,'orders/confirm/'+id) }
    catch(e) {
      if (!unknown(e)) throw e
      inc(metrics.recovery,'unknownConfirm')
      stage='lookup'
      order=await send(user,stage,'orders/proposals/'+id,true)
      assert.equal(order.proposalId,id)
      if (order.orderId) inc(metrics.recovery,'foundExisting')
      else {
        stage='resubmit'
        order=await send(user,stage,'orders/confirm/'+id)
        inc(metrics.recovery,'sameProposalRetried')
      }
    }
    assert.equal(order.proposalId,id)
    assert.ok(order.orderId && !orders.has(order.orderId))
    assert.equal(order.status,'PENDING_PAYMENT')
    assert.equal(order.totalFen,proposal.totalFen)
    assert.equal(order.items.length,1)
    assert.equal(order.items[0].skuId,sku)
    assert.equal(order.items[0].quantity,1)
    const end=now()
    orders.add(order.orderId)
    completed.set(id,{key:[id,user.id,order.orderId,sku,1,order.totalFen,'PENDING_PAYMENT'].join('\t'),sku,
      receipt:key && [user.id,key,sku].join('\t'),
      ms:end-began, end:end-start})
    return true
  } catch(e) {
    if (!recording || e.code==='ERR_ASSERTION') throw e
    inc(metrics.failures,stage+'/'+(e.code||e.name))
    return false // retire ambiguous carts, never start the next order with an unknown quantity
  }
}
function distribution(rows) {
  const values=rows.map(x=>x.ms).sort((a,b)=>a-b)
  const p=q=>values.length ? round(values[Math.ceil(q*values.length)-1]) : null
  return {n:values.length,p50:p(.5),p95:p(.95),p99:p(.99),max:p(1)}
}
function aggregate(requests, sales, duration) {
  const errors={}, byNode=[0,0,0]
  for (const r of requests) {
    byNode[r.node]++
    if (r.result!=='ok') inc(errors,r.stage+'/'+r.result)
  }
  return {requests:requests.length, byNode, errors, orders:sales.length,
    ordersPerSecond:duration>0 ? round(sales.length/duration):null,
    confirmationMs:distribution(requests.filter(e=>e.stage==='confirm' && e.result==='ok')),
    purchaseMs:distribution(sales)}
}
function reconcile() {
  const lines=sql("SELECT p.proposal_id,p.customer_id,o.order_id,p.items->>'$[0].skuId',"+
    "p.items->>'$[0].quantity',p.total_fen,o.status FROM sale_order o JOIN checkout_proposal p "+
    "USING(proposal_id) WHERE JSON_LENGTH(p.items)=1").split('\n').filter(Boolean)
  const count=Number(sql('SELECT COUNT(*) FROM sale_order'))
  const ids=new Set(lines.map(row=>row.split('\t')[0]))
  const missed=[...completed.keys()].filter(id=>!ids.has(id)).length
  const unexpected=lines.filter(line=>completed.get(line.split('\t')[0])?.key!==line).length
  const bySku={}
  for (const row of completed.values()) inc(bySku,row.sku)
  const stock=sql("SELECT sku_id,on_hand,reserved FROM inventory ORDER BY sku_id").split('\n').map(line=>{
    const [sku,hand,held]=line.split('\t')
    return {sku, onHand:+hand, reserved:+held, expected:bySku[sku]||0}
  })
  const cartRows=Number(sql('SELECT COUNT(*) FROM cart_item'))
  const proposals=Number(sql('SELECT COUNT(*) FROM checkout_proposal'))
  let receipts
  if (keyed) {
    const expected=new Set([...completed.values()].map(row=>row.receipt))
    const actual=sql("SELECT customer_id,BIN_TO_UUID(request_id),sku_id FROM cart_add_receipt")
      .split('\n').filter(Boolean)
    const mismatched=actual.filter(row=>!expected.has(row)).length
    const replayed=Number(sql("SELECT COUNT(*) FROM cart_add_receipt WHERE replayed"))
    receipts={count:actual.length, replayed, mismatched,
      match:actual.length===completed.size && expected.size===completed.size && !mismatched}
  }
  return {count,uniqueProposals:ids.size,missing:missed,unexpectedOrMismatched:unexpected,cartRows,
    unusedProposals:proposals-count,stock,receipts,match:(!receipts || receipts.match) &&
      count===completed.size && count===ids.size && !missed &&
      !unexpected && stock.every(x=>x.reserved===x.expected && x.onHand===1000000)}
}

// Separate from fault injection. Replay an already committed increment through every node,
// including after checkout has removed that item. No additional commerce traffic in metrics.
async function verifyCommittedReplay(user) {
  const sku = user.sku, key=randomUUID()
  const repeat=i=>raw(i%3,'cart/'+sku,user,{},15000,key)
  await repeat(0)
  const replies=await Promise.all(Array.from({length:12},(_,i)=>repeat(i)))
  for (const {data} of replies) {
    assert.equal(data.count,1)
    assert.equal(data.items[0].skuId,sku)
  }
  const {data:draft}=await raw(1,'orders/preview',user,{})
  await raw(2,'orders/confirm/'+draft.proposalId,user,{})
  assert.equal((await repeat(1)).data.count,0)
  assert.equal(sql('SELECT COUNT(*) FROM cart_add_receipt WHERE replayed'), '1')
  assert.equal(sql('SELECT COUNT(*) FROM cart_item'), '0')
  assert.equal(sql('SELECT COUNT(*) FROM sale_order'), '1')
  assert.equal(sql('SELECT SUM(reserved) FROM inventory'), '1')
  metrics.replayProbe={concurrentRetries:12,nodes:3,quantity:1,afterCheckout:0}
}

function reset() {
  sql('START TRANSACTION; DELETE FROM sale_order; DELETE FROM checkout_proposal; '+
      'DELETE FROM cart_add_receipt; UPDATE inventory SET reserved=0; COMMIT')
  assert.equal(sql('SELECT COUNT(*) FROM cart_item'),'0')
}
const counters=()=>Object.fromEntries(sql("SELECT NAME,COUNT FROM information_schema.innodb_metrics WHERE "+
  "NAME IN ('lock_deadlocks','lock_timeouts','lock_row_lock_waits','lock_row_lock_time')").split('\n')
  .map(row=>{const [k,v]=row.split('\t'); return [k,+v]}))

async function main() {
  await Promise.all(ports.map((_,i)=>launch(i)))
  const skus=sql('SELECT sku_id FROM inventory ORDER BY sku_id').split('\n')
  assert.equal(skus.length,22)
  sql('UPDATE inventory SET on_hand=1000000')
  const users=[]
  for (let i=0;i<width;i+=12) {
    const batch = Array.from({length:Math.min(12,width-i)},async (_,j)=>{
      const id=i+j
      const {data,cookie}=await raw(id%3,'account/register',null,
        {username:'soak_'+id,password:randomBytes(12).toString('hex')})
      assert.ok(cookie)
      return {cookie,id:data.id,sku:skus[id%skus.length]}
    })
    users.push(...await Promise.all(batch))
  }
  assert.equal(new Set(users.map(u=>u.id)).size,width)
  console.error('accounts ready',width)
  if (keyed) {
    await verifyCommittedReplay(users[0])
    reset()
  }
  for (let j=0;j<2;j++) await Promise.all(users.map(purchase))
  assert.equal(completed.size,2*width)
  assert.ok(reconcile().match)
  reset()
  completed.clear(); attempts.clear(); orders.clear()
  metrics.recovery={}
  const before=counters()
  console.error('measurement started',mode,new Date().toISOString())
  recording=true
  start=now()
  const ticker=setInterval(()=>console.error(round((now()-start)/1000),'s',completed.size,'orders',
    inflight,'inflight',confirmations,'confirm',Object.keys(metrics.failures)),10000)
  ticker.unref()
  let started=0
  async function lane(user) {
    while (now()-start < seconds*1000) {
      started++
      if (!await purchase(user)) break
    }
  }
  await Promise.all([workload==='fault' ? killAndRestart():null,...users.map(lane)])
  const elapsed=now()-start
  clearInterval(ticker)
  active=false
  const sales=[...completed.values()]
  const after=counters()
  metrics.innodb=Object.fromEntries(Object.keys(before).map(k=>[k,after[k]-before[k]]))
  metrics.poolTimeoutLogLines = ports.map((_,i)=>fs.readFileSync(dir+'/'+i+'.log','utf8')
    .split('\n').filter(line=>line.includes('Connection is not available, request timed out')).length)
  metrics.concurrency={peak,mean:round(area/(seconds*1000)),peakConfirm,meanConfirm:round(confirmArea/(seconds*1000))}
  metrics.started=started
  metrics.proposalsAttempted=attempts.size
  metrics.elapsedIncludingDrainMs=round(elapsed)
  metrics.windows=[]
  for (let t=0;t<seconds;t+=10) {
    const stop=Math.min(seconds,t+10)
    const inWindow=e=>e.end>=t*1000 && e.end<stop*1000
    metrics.windows.push({from:t,to:stop,...aggregate(events.filter(inWindow),sales.filter(inWindow),stop-t)})
  }
  const during=e=>e.end<seconds*1000
  metrics.measured=aggregate(events.filter(during),sales.filter(during),seconds)
  metrics.withDrain=aggregate(events,sales,elapsed/1000)
  metrics.stages=Object.fromEntries([...new Set(events.map(r=>r.stage))].map(stage=>
    [stage,distribution(events.filter(r=>r.stage===stage))]))
  metrics.database=reconcile()
  metrics.clean=metrics.database.match && metrics.database.cartRows===0 &&
    started===sales.length+Object.values(metrics.failures).reduce((a,b)=>a+b,0)
  console.log(JSON.stringify(metrics,null,2))
  assert.ok(metrics.clean)
  if (keyed) assert.equal(started,sales.length)
  if (workload==='fault') {
    if (keyed) {
      assert.ok(metrics.recovery.unknownAdd>0)
      assert.equal(metrics.recovery.sameKeyRetried,metrics.recovery.unknownAdd)
    }
    assert.ok(metrics.recovery.unknownConfirm>0)
    assert.ok(metrics.timeline.some(e=>e.action==='readmitted'))
    assert.ok(metrics.windows.at(-1).byNode.every(n=>n>0))
  } else {
    assert.equal(started,sales.length)
    assert.equal(events.length,3*started)
  }
}
main().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{active=false;stop()})
