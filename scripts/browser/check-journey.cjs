/** 由 check-gateway.py 创建临时服务。只允许把 API 路由到本机临时库。 */
const { chromium } = require(process.env.PW || 'playwright')
const chatResponse = require('./chat-response.cjs')
const assert = require('node:assert/strict')
const api = process.env.REMOTE
const agent = 'http://127.0.0.1:'+process.env.AGPORT
const origin = 'http://127.0.0.1:5173'
assert.match(api,/^http:\/\/127\.0\.0\.1:\d+$/)
assert.match(agent,/^http:\/\/127\.0\.0\.1:\d+$/)

// 仅在隔离的测试商城后台操作。管理员凭证不进入顾客页面或模型上下文。
async function raisePrice(sku) {
  const base = api+'/api/admin/price/'
  const headers = {'Authorization':'Bearer '+process.env.TEMP_STAFF,'Content-Type':'application/json'}
  const list = await fetch(base+'list',{headers,redirect:'error'})
  assert.equal(list.status,200)
  const item = (await list.json()).data.find(row=>row.skuId===sku)
  assert.ok(item)
  const updated = await fetch(base+encodeURIComponent(sku),{headers,method:'PUT',redirect:'error',
    body:JSON.stringify({price:((item.priceFen+10000)/100).toFixed(2),quoteVersion:String(item.quoteVersion)})})
  assert.equal(updated.status,200)
  assert.equal((await updated.json()).data.priceFen,item.priceFen+10000)
}

async function journey(browser) {
  const page = await browser.newPage()
  page.setDefaultTimeout(35000)
  const errors = []
  page.on('pageerror', err=>errors.push(err.message))
  const auth = await page.request.post(api+'/api/user/account/login',{data:{username:'journey_buyer', password:process.env.TEST_PASS}})
  assert.equal(auth.status(),200)
  const confirms = []
  const mutations = []
  const turns = []
  await page.route(origin+'/api/**', async route=>{
    const url = new URL(route.request().url())
    const path = url.pathname
    if(route.request().method()!=='GET' && !path.startsWith('/api/user/agent/')) mutations.push(path)
    const response = await route.fetch({url:(path.startsWith('/api/user/agent/') ? agent : api)+path+url.search, timeout:45000})
    if(path.includes('/orders/confirm/')) {
      confirms.push(path)
      if(confirms.length===1) assert.equal(response.status(),409)
      if(confirms.length===2) {
        assert.equal(response.status(),200)
        return route.abort('failed')
      }
    }
    if(path.endsWith('/agent/chat')) {
      const row = await (await chatResponse(response)).json()
      turns.push(row)
      console.log('chat',response.status(),row.tools,row.stop_reason,row.answer?.slice(0,85))
    }
    return route.fulfill({response})
  })
  const button = name=>page.getByRole('button',{name,exact:true}).last()
  const ask = async text=>{
    const input = page.getByLabel('向购物助手提问')
    await input.fill(text)
    await input.press('Enter')
  }
  await page.goto(origin)
  await button('打开 AI 购物助手').click()
  await ask('上次买的电脑屏幕有坏点，我想同款换货，能申请吗？')
  const form=page.locator('form.after-sale')
  await form.waitFor()
  assert.equal(turns.at(-1).refund_options.items[0].exchangeable,1)
  assert.equal(await form.locator('select').last().inputValue(),'')
  await form.locator('select').last().selectOption('exchange')
  await form.getByPlaceholder('请简述原因').fill('屏幕有坏点')
  assert.ok(await button('确认申请换货').isEnabled())
  assert.ok(!(await form.innerText()).includes('预计退款'))
  await form.getByRole('button',{name:'取消',exact:true}).click()
  await button('新对话').click()
  assert.deepEqual(mutations,[])
  turns.length=0
  console.log('PASS 模型查询同款换货资格、顾客选择方式、放弃后未提交售后')
  await ask('上次买的电脑太卡了，能退吗？想再加1000元换一台笔记本。')
  const extra=page.getByLabel('追加预算')
  await extra.waitFor()
  assert.equal(await extra.inputValue(),'1000')
  // 原单唯一时允许查单工具携带资格查询，验收以真实订单与试算金额为准。
  const first = turns[0]
  assert.ok(['find_purchases','find_purchases,check_refund'].includes(first.tools.join(',')))
  assert.equal(first.stop_reason,'refund_preview')
  assert.equal(first.refund_options.mode,'RETURN')
  assert.equal(first.refund_options.items[0].skuId,'SP-AIR13-1')
  assert.equal(first.budget_offer.baseFen,599900)
  assert.equal(first.budget_offer.extra,1000)
  assert.doesNotMatch(first.answer,/【(购物车|物流|退款进度)】/)
  await page.locator('.replace button').click()
  await page.locator('.product-link').first().waitFor()
  const chosen=turns.at(-1).products[0]
  assert.ok(chosen.yuan<=6999 && chosen.sku!=='SP-AIR13-1' && chosen.category==='laptop')
  await page.getByText('我的选购方案',{exact:true}).click()
  await button('保存本次条件').click()
  await button('新对话中继续选购').waitFor()
  await ask('我就买第一款')
  assert.deepEqual(mutations,[])
  await button('确认加入购物车').click()
  await button('核对购物车并结算').click()
  await button('确认创建订单').waitFor()
  assert.deepEqual(mutations,['/api/user/cart/'+chosen.sku,'/api/user/orders/preview'])
  await raisePrice(chosen.sku)
  await button('确认创建订单').click()
  await button('按原需求找替代商品').waitFor()
  const unchanged = (await (await page.request.get(api+'/api/user/orders')).json()).data
  assert.equal(unchanged.length,1)
  assert.equal(unchanged[0].status,'COMPLETED')
  assert.equal(confirms.length,1)
  await button('核对购物车并结算').click()
  await page.locator('.checkout .change').filter({hasText:/增加\s*¥100/}).waitFor()
  assert.equal(confirms.length,1)
  console.log('PASS 旧报价提交被拒绝，重新核价展示差额并等待再次确认')
  await button('确认创建订单').click()
  const lookup = page.waitForResponse(r=>r.request().method()==='GET' &&
    r.url().endsWith('/orders/proposals/' + confirms[1].split('/').pop()))
  await button('核对上次下单结果').click()
  const found = (await (await lookup).json()).data
  assert.ok(found.orderId)
  await page.getByRole('dialog',{name:'购物车'}).getByText(found.orderId,{exact:false}).first().waitFor()
  assert.equal(confirms.length,2)
  assert.notEqual(confirms[0], confirms[1])
  assert.equal(found.proposalId,confirms[1].split('/').pop())
  await button('关闭购物车').click()
  await button('打开 AI 购物助手').click()
  console.log('PASS 退后重选、条件存档、确认加购、结算回包丢失后只读找回原订单')
  await page.getByText('我的选购方案',{exact:true}).click()
  await button('新对话中继续选购').click()
  await page.locator('.product-link').first().waitFor()
  assert.ok(turns.at(-1).products.every(c=>c.yuan<=6999 && c.sku!=='SP-AIR13-1' && c.category==='laptop'))
  const plan = page.getByText('我的选购方案',{exact:true})
  if (!await plan.evaluate(el => el.parentElement.open)) await plan.click()
  await button('删除').click()
  await page.getByText('已删除保存的方案。',{exact:true}).waitFor()
  await ask('预算改为 8000 元，推荐一台能在本机同时用 SOLIDWORKS 2026 和 Revit 2026 的 Windows 笔记本')
  await page.locator('details.constraints').last().waitFor()
  const combined=turns.at(-1)
  assert.equal(combined.constraints.length,2)
  assert.ok(combined.products.length && combined.products.every(c=>c.yuan<=8000 && c.specs.os.startsWith('Windows 11')))
  assert.ok(['SOLIDWORKS','Revit'].every(name=>combined.evidence.some(d=>d.product===name)))
  const own = await page.request.get(api+'/api/user/orders')
  const rows=(await own.json()).data
  assert.equal(rows.length,2)
  const fresh=rows.find(o=>o.status==='PENDING_PAYMENT')
  assert.equal(fresh.items[0].skuId,chosen.sku)
  assert.equal(fresh.totalFen,Math.round(chosen.yuan*100)+10000)
  await ask('请取消这笔待付款订单 '+fresh.orderId)
  await button('确认取消订单').waitFor()
  assert.equal((await (await page.request.get(api+'/api/user/orders')).json()).data.find(o=>o.orderId===fresh.orderId).status,'PENDING_PAYMENT')
  await button('确认取消订单').click()
  await page.getByText('订单已关闭。',{exact:false}).last().waitFor()
  assert.deepEqual(mutations,['/api/user/cart/'+chosen.sku,'/api/user/orders/preview',confirms[0],
    '/api/user/orders/preview',...confirms.slice(1),'/api/user/orders/'+fresh.orderId+'/cancel'])
  assert.deepEqual(errors,[])
  console.log('PASS 跨对话恢复、清除、双软件筛选与证据归属')
}
;(async()=>{
  const browser=await chromium.launch({channel:'chrome',headless:true})
  try { await journey(browser) } finally { await browser.close() }
})().catch(err=>{console.error(err); process.exitCode=1})
