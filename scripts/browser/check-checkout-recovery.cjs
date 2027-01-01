// 仅由 check-checkout-recovery 创建的临时商城调用。商城响应来自 Java，最后一例离线构造助手入口。
const { chromium } = require(process.env.PW || 'playwright')
const { execFileSync } = require('node:child_process')
const assert = require('node:assert/strict')
const [dir, mysql, port] = process.argv.slice(2)
assert.match(dir, /^\/tmp\/salegent-recovery\.[A-Za-z0-9]+$/)
assert.match(port, /^\d+$/)
const url = 'http://127.0.0.1:' + port
const sql = statement => execFileSync(mysql, ['--defaults-file=' + dir + '/client.cnf', '--protocol=socket',
  '--socket=' + dir + '/db.sock', '-uroot', '-Ns', 'checkout_test', '-e', statement], {encoding:'utf8'}).trim()
const stock = "SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1'"
const initial = Number(sql(stock))
function check(orders, held, cart) {
  const row = sql('SELECT (SELECT COUNT(*) FROM sale_order), (' + stock + '), (SELECT COALESCE(SUM(quantity),0) FROM cart_item)')
  assert.deepEqual(row.split('\t').map(Number), [orders, initial + held, cart])
}

async function run() {
  const browser = await chromium.launch()
  try {
    const page = await browser.newPage({baseURL:url, viewport:{width:1280,height:900}})
    page.setDefaultTimeout(8000)
    const api = page.request
    const button = name => page.getByRole('button', { name, exact:true })
    const dialog = page.getByRole('dialog', { name:'购物车' })
    const visible = text => dialog.getByText(text).first().waitFor()
    const request = async (method, path, status=200, data={}) => {
      const result = await api.fetch('/api/user/' + path, {method, ...(method==='POST' ? {data} : {})})
      assert.equal(result.status(), status, method + ' ' + path)
      if (status === 200) return (await result.json()).data
    }
    const post = (path, data={}) => request('POST', path, 200, data)
    const attempts = [], errors = [], reads = []
    page.on('pageerror', e => errors.push(e.message))
    page.on('request', req => {
      const path = new URL(req.url()).pathname
      if (req.method()==='POST' && path.includes('/orders/confirm/')) attempts.push(path.split('/').pop())
      if (req.method()==='GET' && path.includes('/orders/proposals/')) reads.push(path.split('/').pop())
    })
    const owner = {username:'checkout_owner',password:'test-only-123'}
    const user = await post('account/register', owner)
    const marker = () => page.evaluate(id => sessionStorage.getItem('salegent:checkout:' + id), user.id)
    const add = () => post('cart/SP-AIR13-1')
    const start = async () => {
      await page.goto('/')
      await page.getByText(owner.username, {exact:true}).first().waitFor()
      await button('购物车').click()
      await button('去结算').click()
      await button('确认下单').waitFor()
    }
    const interrupt = async afterCommit => {
      await start()
      let created
      await page.route('**/api/user/orders/confirm/*', async route => {
        if (afterCommit) {
          const response = await route.fetch()
          assert.equal(response.status(), 200)
          created = (await response.json()).data
        }
        await route.abort('connectionreset')
      }, {times:1})
      await button('确认下单').click()
      await visible(/暂时无法确认下单结果/)
      const id = attempts.at(-1)
      assert.match(id, /^[0-9a-f-]{36}$/)
      assert.equal(await marker(), id)
      if (afterCommit) assert.equal(created.proposalId, id)
      return {id, created}
    }
    const restore = async (id, status=200) => {
      const before = attempts.length
      const read = page.waitForResponse(r => r.url().endsWith('/orders/proposals/' + id))
      await page.reload()
      const response = await read
      assert.equal(response.status(), status)
      assert.match(response.headers()['cache-control'], /no-store/)
      await dialog.waitFor()
      assert.equal(attempts.length, before)
    }
    // 截住浏览器原始 POST。页面重新加载后仍按原地址、请求体和身份将它投递给商城。
    const holdConfirm = async () => {
      await start()
      let accept
      const held = new Promise(resolve => { accept = resolve })
      await page.route('**/api/user/orders/confirm/*', route => accept(route), {times:1})
      await button('确认下单').click()
      const route = await held
      assert.equal(route.request().method(), 'POST')
      const id = route.request().url().split('/').pop()
      assert.equal(await marker(), id)
      return {id, deliver: () => route.fetch({maxRetries:0})}
    }

    // 请求已提交，网络却断了。过了确认单有效期也应定位到同一张待付款订单。
    await add()
    const a = await interrupt(true)
    check(1, 1, 0)
    sql("UPDATE checkout_proposal SET expires_at=0 WHERE proposal_id='" + a.id + "'")
    await restore(a.id)
    await visible(a.created.orderId)
    await button('去付款').waitFor()
    assert.deepEqual(attempts, [a.id])
    assert.equal(await marker(), null)
    check(1, 1, 0)
    await post('orders/' + a.created.orderId + '/cancel')
    assert.equal((await request('GET','orders/proposals/' + a.id)).status, 'CLOSED')
    await request('DELETE','orders/proposals/' + a.id,409)
    check(1, 0, 0)
    console.log('PASS 提交后丢响应，刷新找回原单，未自动重发。已关闭订单仍可核对。')

    // 请求根本没到服务端。换号不读取原确认单，原顾客登录后仍能恢复。
    await add()
    const b = await interrupt(false)
    await post('account/logout')
    await request('GET','orders/proposals/' + b.id,401)
    await post('account/register', {username:'another_buyer',password:'test-only-456'})
    const before = reads.length
    await page.reload()
    await page.getByText('another_buyer',{exact:true}).first().waitFor()
    assert.equal(reads.length, before)
    assert.equal(await dialog.count(), 0)
    for (const method of ['GET','DELETE']) await request(method,'orders/proposals/' + b.id,404)
    await request('POST','orders/confirm/' + b.id,404)
    await request('GET','orders/proposals/' + a.id,404)
    await post('account/logout')
    await post('account/login',owner)
    await page.setViewportSize({width:390,height:844})
    await restore(b.id)
    await button('用原确认单重试').waitFor()
    assert.ok(await dialog.evaluate(d => d.scrollWidth <= d.clientWidth + 1))
    check(1, 0, 1)
    assert.equal(await marker(), b.id)
    const ids = []
    await page.route('**/api/user/orders/confirm/*', async route => {
      const responses = await Promise.all(Array.from({length:4}, () => route.fetch()))
      for (const response of responses) {
        assert.equal(response.status(),200)
        ids.push((await response.json()).data.orderId)
      }
      await route.fulfill({response:responses[0]})
    }, {times:1})
    await button('用原确认单重试').click()
    await button('去付款').waitFor()
    assert.deepEqual(attempts, [a.id,b.id,b.id])
    assert.equal(ids.length,4)
    assert.equal(new Set(ids).size,1)
    check(2, 1, 0)
    await post('orders/' + ids[0] + '/cancel')
    console.log('PASS 断在提交前，游客 401、换号 404；原账号手动重试，4 个并发提交仅建 1 单、预占 1 件。')

    await add()
    const c = await holdConfirm()
    await page.route('**/api/user/orders/proposals/*', r=>r.abort(), {times:1})
    await page.reload()
    await visible(/暂时无法确认下单结果/)
    assert.equal(await marker(), c.id)
    await button('核对上次下单结果').click()
    await button('用原确认单重试').waitFor()
    check(2, 0, 1)
    await button('放弃本次结算，保留购物车').click()
    await button('去结算').waitFor()
    check(2, 0, 1)
    assert.equal((await c.deliver()).status(),404)
    assert.equal(await marker(), null)
    check(2, 0, 1)
    const d = await holdConfirm()
    await restore(d.id)
    await button('放弃本次结算，保留购物车').waitFor()
    check(2, 0, 1)
    const committed = await d.deliver()
    assert.equal(committed.status(),200)
    const original = (await committed.json()).data
    assert.equal(original.proposalId, d.id)
    check(3, 1, 0)
    const discardResponse = page.waitForResponse(r => r.request().method()==='DELETE' && r.url().endsWith(d.id))
    await button('放弃本次结算，保留购物车').click()
    assert.equal((await discardResponse).status(),409)
    await visible(/订单已经生成/)
    assert.equal(await marker(), d.id)
    await button('核对上次下单结果').click()
    await visible(original.orderId)
    check(3, 1, 0)
    await post('orders/' + original.orderId + '/cancel')
    console.log('PASS 核对再次断网仍保留编号。放弃先完成则迟到提交失败；提交先完成则放弃返回 409，原单保留。')

    await add()
    const e = await interrupt(false)
    sql("UPDATE checkout_proposal SET expires_at=0 WHERE proposal_id='" + e.id + "'")
    await restore(e.id,409)
    await visible(/已过期/)
    assert.equal(await marker(), null)
    const f = await interrupt(false)
    await restore(f.id)
    sql("UPDATE sku_price SET price_fen=price_fen+1 WHERE sku_id='SP-AIR13-1'")
    await button('用原确认单重试').click()
    await visible(/价格或库存已变动/)
    assert.equal(await marker(), null)
    check(3, 0, 1)
    assert.deepEqual(errors, [])
    console.log('PASS 未下单即过期、重试前改价均拦截，购物车保留、库存不变。')

    // 留住 A 的核对响应，在同一标签页登录 B，再放行 A 的响应。
    const g = await interrupt(true)
    let signal, resume
    const started = new Promise(resolve => { signal = resolve })
    const gate = new Promise(resolve => { resume = resolve })
    await page.route('**/api/user/orders/proposals/' + g.id, async route => {
      const response = await route.fetch()
      signal()
      await gate
      await route.fulfill({response})
    }, {times:1})
    await page.reload()
    await started
    await post('account/logout')
    await post('account/login', {username:'another_buyer',password:'test-only-456'})
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await page.getByText('another_buyer',{exact:true}).first().waitFor()
    await dialog.waitFor({state:'detached'})
    const delivered = page.waitForResponse(r => r.url().endsWith(g.id))
    resume()
    await (await delivered).finished()
    await button('购物车').click()
    await visible(/购物车还是空的/)
    assert.equal(await page.getByText(g.created.orderId).count(),0)
    assert.equal(await button('核对上次下单结果').count(),0)
    assert.equal(await marker(),g.id)
    await post('account/logout')
    await post('account/login',owner)
    // 只布置模拟已付状态，不接网关，独立断开售后查询。
    sql("INSERT INTO payment_attempt(payment_id,order_id,request_id,amount_fen,status,transaction_id,created_at,check_at) " +
      "SELECT UUID(),o.order_id,UUID(),p.total_fen,'SUCCESS',UUID(),UNIX_TIMESTAMP(),0 FROM sale_order o " +
      "JOIN checkout_proposal p USING(proposal_id) WHERE p.proposal_id='" + g.id + "';" +
      "UPDATE sale_order SET status='PAID' WHERE proposal_id='" + g.id + "'")
    await page.route('**/api/user/refunds', r => r.abort(), {times:1})
    await restore(g.id)
    await visible(/暂时无法获取售后记录/)
    await visible(g.created.orderId)
    await visible(/已付款 · 待发货/)
    assert.equal(await marker(), null)
    check(4, 1, 0)
    assert.deepEqual(errors, [])
    console.log('PASS 换号后迟到响应不展示；恢复已付订单时售后接口断网，仍可查看订单。')

    // 只替代模型返回的 checkout 动作。预览、确认、核对均经真实接口。
    await add()
    await page.goto('/')
    await page.getByText(owner.username, {exact:true}).first().waitFor()
    await page.route('**/api/user/agent/**', route => {
      const chat = route.request().url().endsWith('/chat')
      return route.fulfill({json:chat ? {answer:'请先核对购物车。',action:'checkout',revision:1} : {}})
    })
    await button('打开 AI 购物助手').click()
    const input = page.getByLabel('向购物助手提问')
    await input.fill('帮我结算购物车')
    await input.press('Enter')
    await button('核对购物车并结算').click()
    const sent = attempts.length
    let recovered
    await page.route('**/api/user/orders/confirm/*', async route => {
      const response = await route.fetch()
      assert.equal(response.status(),200)
      recovered = (await response.json()).data
      await route.abort('connectionreset')
    }, {times:1})
    await button('确认创建订单').click()
    await button('核对上次下单结果').click()
    await visible(recovered.orderId)
    assert.equal(attempts.length,sent+1)
    assert.equal(reads.at(-1),recovered.proposalId)
    assert.equal(await marker(),null)
    check(5, 2, 0)
    assert.deepEqual(errors, [])
    console.log('PASS 离线助手结算卡丢响应，跳转商城核对，找回同一订单，无重复提交。')
    await button('关闭购物车').click()
    await page.unroute('**/api/user/agent/**')
    const writes = []
    await page.route('**/api/user/agent/**', async route => {
      const req = route.request()
      if (req.url().endsWith('/chat')) return route.fulfill({json:{
        answer:'请核对修改',revision:2,continuation:'session-2',
        plan_memory:{operation:'save',version:'version-1',conditions:{budget_yuan:8000}},
        savable:{conditions:{budget_yuan:6000},snapshot:'snapshot-2'}
      }})
      if (req.url().endsWith('/plan') && req.postDataJSON()?.operation==='save') {
        writes.push(req.postDataJSON())
        return route.fulfill({status:409,json:{detail:'stale'}})
      }
      return route.fulfill({json:{}})
    })
    await page.setViewportSize({width:390,height:844})
    await button('打开 AI 购物助手').click()
    await input.fill('把已存预算调整为6000元')
    await input.press('Enter')
    const diff=page.locator('.memory-card .difference')
    await diff.waitFor()
    assert.match(await diff.innerText(),/8000.*6000/)
    assert.ok(await diff.evaluate(el => el.scrollWidth <= el.clientWidth))
    assert.equal(writes.length,0)
    await button('确认覆盖方案').click()
    await page.getByText('方案或条件已变化，请重新查看。',{exact:true}).waitFor()
    assert.deepEqual(writes,[{operation:'save',version:'version-1',continuation:'session-2',snapshot:'snapshot-2'}])
    assert.equal(await button('确认覆盖方案').count(),0)
    assert.deepEqual(errors,[])
    console.log('PASS 移动宽度展示新旧预算，仅确认后提交版本与快照，冲突后停用旧卡。')
    await require('./check-cart-tabs.cjs')(browser, url)
  } finally {
    await browser.close()
  }
}
const timeout = setTimeout(() => { console.error('浏览器验收超时'); process.exit(1) }, 120000)
run().catch(e=>{ console.error(e); process.exitCode=1 }).finally(()=>clearTimeout(timeout))
