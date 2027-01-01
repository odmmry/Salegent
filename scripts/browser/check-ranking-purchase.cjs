/** 仅从 check-ranking-purchase.py 的临时商城执行。 */
const {chromium} = require(process.env.PW || 'playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const web = process.env.STREAM_WEB
const control = process.env.RANK_FIXTURE
assert.match(web, /^http:\/\/127\.0\.0\.1:\d+$/)
assert.ok(control && fs.statSync(control).isDirectory())

async function run() {
  const browser = await chromium.launch({headless:true})
  try {
    const page = await browser.newPage({viewport:{width:1300,height:1220},deviceScaleFactor:1.5})
    page.setDefaultTimeout(10000)
    const errors = [], attempts = []
    page.on('pageerror', e=>errors.push(e.message))
    page.on('request', req=>{
      const url = new URL(req.url())
      if (req.method()==='POST' && url.pathname.startsWith('/api/user/cart/')) attempts.push(url)
    })
    const api = web + '/api/user'
    const register = await page.request.post(api+'/account/register', {
      data:{username:'trial'+Date.now(),password:'Trial'+Date.now()}
    })
    assert.equal((await register.json()).code,1)
    const count = async()=> (await (await page.request.get(api+'/cart')).json()).data.count
    assert.equal(await count(),0)
    await page.goto(web)
    await page.getByRole('button',{name:'打开 AI 购物助手', exact:true}).click()
    const input = page.getByLabel('向购物助手提问')
    const log = page.locator('.log')
    const panel = page.locator('.shopping-panel')
    const button = log.getByRole('button',{name:'确认加入购物车',exact:true})
    const capture = async name=>{
      if (process.env.RANK_SCREENSHOTS) {
        await page.waitForTimeout(300)
        await panel.screenshot({path:path.join(process.env.RANK_SCREENSHOTS, name+'.png')})
      }
    }
    const submit = async text=>{await input.fill(text); await input.press('Enter')}
    const click = async()=>{
      const next = page.waitForResponse(r=>r.url().includes('/api/user/cart/') && r.request().method()==='POST')
      await button.click()
      return (await next).status()
    }
    await submit('1 万元以内的台式机，挑 3 个不同品牌，按内存从大到小，同内存选便宜的')
    await log.locator('.ranking summary').click()
    const items = log.locator('.product-link')
    assert.equal(await items.count(),3)
    assert.match(await items.first().innerText(),/内存 64 GB/)
    assert.match(await items.last().innerText(),/4,499/)
    await page.waitForFunction(()=>[...document.querySelectorAll('.log .product-link img')].every(i=>i.naturalWidth>0))
    await capture('ranking')
    await page.setViewportSize({width:390,height:840})
    await submit('买第三款')
    await button.waitFor()
    assert.match(await items.last().innerText(),/内存 32 GB/)
    fs.writeFileSync(path.join(control,'preview'),'')
    for (let i=0;i<100 && !fs.existsSync(path.join(control,'updated'));i++) await page.waitForTimeout(100)
    assert.ok(fs.existsSync(path.join(control,'updated')))
    assert.equal(await click(),409)
    const recheck = log.getByRole('button',{name:'重新核对这款'})
    await recheck.waitFor()
    assert.equal(await count(),0)
    await capture('stale')
    await recheck.click()
    await button.waitFor()
    assert.equal(await count(),0)
    assert.equal(attempts.length,1)
    assert.match(await items.last().innerText(),/内存 16 GB/)
    assert.match(await log.innerText(),/内存从 32\s*GB 变为 16\s*GB/)
    assert.equal(await log.evaluate(e=>e.scrollWidth<=e.clientWidth+1),true)
    await capture('rechecked')
    assert.equal(await click(),200)
    await log.getByText(/已加入购物车 · 1 件/).last().waitFor()
    assert.equal(await count(),1)
    assert.equal(attempts.length,2)
    for (const url of attempts) {
      assert.equal(url.pathname,'/api/user/cart/EX-D6248EF9FE-5')
      assert.equal(url.searchParams.get('expectedUnitFen'),'449900')
    }
    const [before,after] = attempts.map(u=>Number(u.searchParams.get('expectedContentVersion')))
    assert.ok(before>0 && after===before+1)
    assert.deepEqual(errors,[])
    console.log('PASS 同一配置 32 GB → 16 GB，售价不变，旧卡 409，复核后再次确认 200')
  } finally { await browser.close() }
}
run().catch(e=>{console.error(e);process.exitCode=1})
