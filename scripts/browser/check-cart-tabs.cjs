// 使用 check-checkout-recovery 的一次性商城。同一个 Cookie 会话，两个独立的 Vue 实例。
const assert = require('node:assert/strict')

module.exports = async function checkTabs(browser, baseURL) {
  const context = await browser.newContext({baseURL})
  context.setDefaultTimeout(8000)
  const api = context.request
  const user = 'two_windows'
  const a = await context.newPage()
  const b = await context.newPage()
  const errors = []
  const changes = []
  const btn = (page, name) => page.getByRole('button', {name, exact:true})
  const shows = (page, n) => page.getByText('可购 ' + n + ' 件', {exact:false}).first().waitFor()
  const post = async (path, data={}) => {
    const res = await api.post('/api/user/' + path, {data})
    assert.equal(res.status(), 200)
  }
  try {
    await post('account/register', {username:user, password:'test-only-123'})
    await post('cart/SP-AIR13-1')
    await a.setViewportSize({width:390,height:800})
    for (const p of [a,b]) {
      p.on('pageerror', e => errors.push(e.message))
      p.on('request', r => {
        if (r.method()!=='GET' && /\/user\/(cart|orders\/confirm)\//.test(r.url()))
          changes.push(r.method())
      })
      await p.goto('/')
      await p.getByText(user, {exact:true}).first().waitFor()
      await btn(p,'购物车').click()
      await shows(p,1)
      await p.waitForFunction(() => !document.querySelector('.checkout').disabled)
    }
    // 服务端已提交但响应丢失，页面只能用相同操作键再试一次。新点击需要新键。
    const keys = []
    await b.route(url => url.pathname === '/api/user/cart/SP-AIR13-1', async route => {
      if (route.request().method() !== 'POST') return route.continue()
      keys.push(route.request().headers()['idempotency-key'])
      if (keys.length === 1) {
        assert.equal((await route.fetch()).status(),200)
        return route.abort('connectionreset')
      }
      return route.continue()
    })
    await btn(b,'增加一件').click()
    await shows(b,2)
    await shows(a,2)
    assert.equal(keys.length,2)
    assert.match(keys[0],/^[0-9a-f-]{36}$/)
    assert.equal(keys[0], keys[1])
    assert.equal((await (await api.get('/api/user/cart')).json()).data.count,2)
    await btn(b,'减少一件').click()
    await shows(b,1)
    await shows(a,1)
    console.log('PASS 加购提交后断网，同键补发仅增加一件。')
    changes.length = 0
    // 暂扣 A 的旧快照，B 连续编辑两次，A 只应补读一次。
    let release, ready
    const gate = new Promise(resolve => { release = resolve })
    const captured = new Promise(resolve => { ready = resolve })
    let reads = 0
    await a.route('**/api/user/cart', async route => {
      reads++
      if (reads !== 1) return route.continue()
      const response = await route.fetch()
      ready()
      await gate
      await route.fulfill({response})
    })
    await a.evaluate(() => {
      window.testSignals = 0
      window.probe = new BroadcastChannel('salegent:cart')
      window.probe.onmessage = () => { window.testSignals++ }
    })
    await btn(a, '刷新').click()
    await captured
    await btn(b,'增加一件').click()
    await shows(b,2)
    await a.getByText('正在核对购物车…').waitFor()
    await btn(b,'增加一件').click()
    await shows(b,3)
    assert.equal(new Set(keys).size,3)
    await a.waitForFunction(() => window.testSignals === 2)
    await a.evaluate(() => window.probe.close())
    assert.ok(await btn(a,'去结算').isDisabled())
    release()
    await shows(a,3)
    assert.equal(reads,2)
    await a.unroute('**/api/user/cart')
    console.log('PASS 双标签旧读延迟，连续两次编辑只补读一次，数量同步为 3。')

    await btn(a,'去结算').click()
    await btn(a,'确认下单').waitFor()
    await btn(b,'减少一件').click()
    await shows(b,2)
    await a.getByText(/当前确认单已停用/).waitFor()
    assert.equal(await btn(a,'确认下单').count(),0)
    await a.getByRole('button',{name:/返回购物车/}).click()
    await shows(a,2)
    await a.waitForFunction(() => !document.querySelector('.checkout').disabled)
    await a.route('**/api/user/cart', r => r.abort('connectionreset'), {times:1})
    await btn(b,'减少一件').click()
    await shows(b,1)
    await a.getByText(/购物车尚未核实/).waitFor()
    for (const name of ['增加一件','移除','去结算']) assert.ok(await btn(a,name).isDisabled())
    await btn(a,'刷新').click()
    await shows(a,1)
    console.log('PASS 手机宽度旧确认单撤下，补读断网后禁用编辑和结算，手动刷新恢复。')

    await btn(a,'关闭购物车').click()
    await a.route('**/api/user/agent/**', r => r.fulfill({json:r.request().url().endsWith('/chat')
      ? {answer:'请核对。', action:'checkout', revision:1} : {}}))
    await btn(a,'打开 AI 购物助手').click()
    await a.getByLabel('向购物助手提问').fill('结算购物车')
    await a.getByLabel('向购物助手提问').press('Enter')
    await btn(a,'核对购物车并结算').click()
    await btn(a,'确认创建订单').waitFor()
    await btn(b,'增加一件').click()
    await shows(b,2)
    await btn(a,'重新核对购物车').click()
    await a.getByText(/本次增加/).waitFor()
    await btn(a,'确认创建订单').waitFor()
    assert.deepEqual(changes, ['POST','POST','PATCH','PATCH','POST'])
    assert.equal((await (await api.get('/api/user/orders')).json()).data.length,0)
    await btn(b,'关闭购物车').click()
    await b.getByText(user,{exact:true}).first().click()
    await btn(b,'退出登录').click()
    await a.locator('button.account').getByText('登录',{exact:true}).waitFor()
    assert.equal(await btn(a,'确认创建订单').count(),0)
    assert.deepEqual(errors,[])
    // 模拟 Cookie 已换号，而广播未到达。旧页的加购不能写进新账号。
    await post('account/login', {username:user, password:'test-only-123'})
    await a.reload()
    await a.getByText(user,{exact:true}).first().waitFor()
    await btn(a,'购物车').click()
    await shows(a,2)
    await post('account/logout')
    await post('account/register', {username:'other_tab_user', password:'test-only-123'})
    const refused = a.waitForResponse(r => r.url().includes('/cart/SP-AIR13-1') && r.request().method()==='POST')
    await btn(a,'增加一件').click()
    assert.equal((await refused).status(),401)
    await a.getByText('other_tab_user',{exact:true}).first().waitFor()
    assert.equal((await (await api.get('/api/user/cart')).json()).data.count,0)
    assert.deepEqual(errors,[])
    console.log('PASS 模拟换号广播丢失，旧页加购被服务端拒绝，新账号购物车仍为空。')
    console.log('PASS 跨标签修改后助手重核金额，无自动下单，退出登录后另一页撤下确认入口。')
  } finally {
    await context.close()
  }
}
