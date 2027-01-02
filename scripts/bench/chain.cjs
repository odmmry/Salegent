// Only started inside the isolated environment created by check-chain.py.
const http = require('node:http'),
  fs = require('node:fs'),
  assert = require('node:assert/strict')
const { randomUUID, randomBytes } = require('node:crypto')
const { setTimeout: sleep } = require('node:timers/promises')
const [dir, port, n, seconds, mode, rateArg, tracing] = process.argv.slice(2)
const isolated = process.env.CHAIN_DOCKER === "1"
const rate = Number(rateArg || 0)
const width = Number(n),
  duration = Number(seconds) * 1000
assert.match(dir, /^\/tmp\/sgchain-[\w-]+$/)
const skus = fs
  .readFileSync(dir + '/skus', 'utf8')
  .trim()
  .split('\n')
const agent = new http.Agent({ keepAlive: true, maxFreeSockets: width })
const bins = Array.from({ length: duration / 10000 }, () => ({ orders: 0, requests: 0, errors: 0 }))
const clock = () => performance.now(),
  inc = (m, k) => (m[k] = (m[k] || 0) + 1)
let start = 0,
  active = 0,
  peak = 0,
  last = 0,
  area = 0,
  measuring = false
const errors = {},
  stages = {},
  times = {},
  nodes = {},
  recover = {},
  failures = {},
  durations = [],
  completed = [],
  rows = []
const seen = new Set()
const timings = [], slots = []
let seq = 0
const tick = () => clock() - start
function track(t, delta) {
  const end = Math.min(t, duration)
  area += (end - last) * active
  last = end
  active += delta
  peak = Math.max(active, peak)
}
function req(path, u, body, key, stage) {
  const t = tick()
  const number = ++seq
  let connect, header, proxy, socketMs, finishMs
  if (measuring) track(t, 1)
  return new Promise((resolve, reject) => {
    const headers = { 'Content-Type': 'application/json' }
    if (measuring) headers['X-Chain-Seq'] = String(number)
    if (u) Object.assign(headers, { Cookie: u.cookie, 'X-Expected-Customer': u.id })
    if (key) headers['Idempotency-Key'] = key
    const r = http.request(
      { host: isolated ? 'chain-gateway' : '127.0.0.1', port, agent, method: body ? 'POST' : 'GET', path: '/api/user/' + path, headers },
      (res) => {
        let b = ''
        res.on('data', (s) => (b += s))
        res.on('error', reject)
        res.on('end', () => {
          if (tracing) proxy = Number(res.headers['x-chain-proxy']) * 1000
          connect = Number(res.headers['x-chain-connect']) * 1000
          header = Number(res.headers['x-chain-header']) * 1000
          if (measuring) inc(nodes, res.headers['x-chain-node'] || 'none')
          if (res.statusCode !== 200)
            return reject(Object.assign(new Error(), { code: 'http' + res.statusCode }))
          try {
            const x = JSON.parse(b)
            assert.equal(x.code, 1)
            resolve({ data: x.data, cookie: res.headers['set-cookie']?.[0].split(';')[0] })
          } catch (e) {
            reject(e)
          }
        })
      },
    )
    if (tracing) {
      r.once('socket', () => { socketMs = tick() - t })
      r.once('finish', () => { finishMs = tick() - t })
    }
    r.on('error', reject)
    r.setTimeout(20000, () => r.destroy(Object.assign(new Error(), { code: 'timeout' })))
    r.end(body && JSON.stringify(body))
  })
    .catch((e) => {
      if (measuring) {
        inc(errors, stage + '/' + e.code)
        const bin = bins[Math.floor(tick() / 10000)]
        if (bin) bin.errors++
      }
      throw e
    })
    .finally(() => {
      if (measuring) {
        const end = tick()
        track(end, -1)
        inc(stages, stage)
        const bin = bins[Math.floor(end / 10000)]
        if (bin) {
          bin.requests++
          if (stage !== 'browse') {
            const trace = [number, end - t, connect, header]
            if (isolated) trace.push(u.slot, stage)
            if (tracing) trace.push(socketMs, finishMs, proxy)
            timings.push(trace)
          }
          ;(times[stage] ??= []).push(end - t)
        }
      }
    })
}
async function purchase(u) {
  const sku = u.sku,
    key = randomUUID()
  let stage = 'add',
    proposal
  const begin = tick()
  for (let attempt = 0; attempt <= 18; ) {
    try {
      if (stage === 'add') {
        const { data: c } = await req('cart/' + sku, u, {}, key, stage)
        assert.equal(c.count, 1)
        assert.equal(c.items[0].skuId, sku)
        stage = 'preview'
      }
      if (stage === 'preview') {
        proposal = (await req('orders/preview', u, {}, null, stage)).data
        assert.equal(proposal.items.length, 1)
        assert.equal(proposal.items[0].skuId, sku)
        stage = 'confirm'
      }
      let o
      if (stage === 'lookup') {
        o = (await req('orders/proposals/' + proposal.proposalId, u, null, null, stage)).data
        if (o.orderId) inc(recover, 'found')
        else {
          inc(recover, 'resubmit')
          stage = 'confirm'
        }
      }
      if (stage === 'confirm')
        o = (await req('orders/confirm/' + proposal.proposalId, u, {}, null, stage)).data
      const end = tick()
      assert.ok(o.orderId && !seen.has(o.orderId))
      seen.add(o.orderId)
      assert.equal(o.proposalId, proposal.proposalId)
      assert.equal(o.items[0].skuId, sku)
      assert.equal(o.items[0].quantity, 1)
      assert.equal(o.totalFen, proposal.totalFen)
      assert.ok(['PENDING_PAYMENT', 'CLOSED'].includes(o.status))
      rows.push([o.orderId, proposal.proposalId, u.id, key, sku, o.totalFen].join('\t'))
      const bin = bins[Math.floor(end / 10000)]
      if (bin) {
        bin.orders++
        durations.push([end, end - begin])
      }
      if (mode === 'auto') completed.push([begin, end])
      if (attempt) inc(recover, 'completed')
      return true
    } catch (e) {
      if (e.code === 'ERR_ASSERTION') throw e
      if (
        !['db', 'switch', 'auto'].includes(mode) ||
        !['http502', 'http503', 'http504', 'http500', 'ECONNRESET', 'EPIPE', 'timeout'].includes(e.code) ||
        ++attempt > 18 ||
        tick() - begin > 60000
      ) {
        inc(failures, stage + '/' + e.code)
        return false
      }
      if (stage === 'confirm') stage = 'lookup'
      await sleep(Math.min(2000, 200 * 2 ** attempt) + Math.random() * 300)
    }
  }
}
function stats(a) {
  a.sort((x, y) => x - y)
  const p = (q) => +(a[Math.ceil(q * a.length) - 1] || 0).toFixed(2)
  return { n: a.length, p50: p(0.5), p95: p(0.95), p99: p(0.99), max: p(1) }
}
// Generate arrivals independently of completions. A user with an in-flight order
// cannot be reused. A late or exhausted slot remains visible in the report.
async function openLoop(users) {
  const free = users.slice()
  const started = [], scheduled = [], finished = [], inflight = new Set()
  const planned = duration * rate / 1000
  let skippedBusy = 0, skippedLate = 0, exhausted = 0, fatal
  for (const b of bins) Object.assign(b, { starts: 0, missed: 0 })
  for (let slot = 0; slot < planned; slot++) {
    const due = slot * 1000 / rate
    while (tick() < due) await sleep(Math.max(1, Math.floor(due - tick())))
    const now = tick()
    const b = bins[Math.floor(due / 10000)]
    if (now >= duration || !free.length) {
      if (now >= duration) skippedLate++
      else skippedBusy++
      b.missed++
      continue
    }
    const u = free.shift()
    u.slot = slot
    started.push(now - due)
    bins[Math.floor(now / 10000)].starts++
    const task = purchase(u).then(ok => {
      if (ok) {
        const end = tick()
        if (isolated) slots.push([slot, now, end])
        scheduled.push(end - due)
        finished.push(end - now)
        free.push(u)
      } else exhausted++
    }).catch(err => { fatal ??= err }).finally(() => inflight.delete(task))
    inflight.add(task)
  }
  while (tick() < duration) await sleep(1)
  await Promise.all(inflight)
  if (fatal) throw fatal
  return { rate, planned, skippedLate, skippedBusy, exhausted,
    dispatchLag: stats(started), scheduledLatency: stats(scheduled), serviceLatency: stats(finished) }
}

async function main() {
  const users = []
  for (let i = 0; i < width; i += 16) {
    users.push(
      ...(await Promise.all(
        Array.from({ length: Math.min(16, width - i) }, async (_, j) => {
          const { data, cookie } = await req('account/register', null, {
            username: 'buyer_' + (i + j),
            password: randomBytes(12).toString('hex'),
          })
          assert.ok(cookie)
          return { id: data.id, cookie, sku: skus[(i + j) % skus.length] }
        }),
      )),
    )
  }
  assert.equal(new Set(users.map((x) => x.id)).size, width)
  // Exercise the live directory before starting. Do not inject orders outside the window.
  for (let i = 0; i < 6; i++) await req('product/storefront')
  fs.writeFileSync(dir + '/start', String(Date.now()))
  if (isolated) {
    while (!fs.existsSync(dir + '/go')) await sleep(1)
    fs.writeFileSync(dir + '/ack', '')
  }
  start = clock()
  measuring = true
  const browse = (async () => {
    while (tick() < duration) {
      try {
        await req('product/storefront', null, null, null, 'browse')
      } catch (e) {
        if (!['db', 'switch', 'auto'].includes(mode)) throw e
      }
      await sleep(300)
    }
  })()
  let arrivals
  if (rate) arrivals = await openLoop(users)
  else await Promise.all(
    users.map(async (u) => {
      while (tick() < duration) {
        if (!(await purchase(u))) break
      }
    }),
  )
  await browse
  const elapsed = Math.round(tick())
  fs.writeFileSync(dir + '/orders', rows.join('\n') + '\n')
  const report = {
    width,
    arrivals,
    seconds: duration / 1000,
    elapsed,
    orders: durations.length,
    withDrain: rows.length,
    failed: failures,
    peak,
    mean: +(area / duration).toFixed(2),
    errors,
    stages,
    recover,
    nodes,
    purchase: stats(durations.map((x) => x[1])),
    latency: Object.fromEntries(Object.entries(times).map(([s, a]) => [s, stats(a)])),
    windows: bins.map((b, i) => ({
      ...b,
      from: i * 10,
      p99: stats(durations.filter((x) => Math.floor(x[0] / 10000) === i).map((x) => x[1])).p99,
    })),
  }
  if (mode === 'auto') fs.writeFileSync(dir + '/completed', JSON.stringify(completed))
  if (isolated) fs.writeFileSync(dir + '/slots', JSON.stringify(slots))
  fs.writeFileSync(dir + '/timings', JSON.stringify(timings))
  fs.writeFileSync(dir + '/client', JSON.stringify(report))
}
main()
  .catch((e) => {
    console.error(
      e.code,
      e.stack
        ?.split('\n')
        .filter((x) => x.includes('chain.cjs'))
        .slice(0, 2),
    )
    process.exit(1)
  })
  .finally(() => agent.destroy())
