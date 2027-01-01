/** 使用 check-gateway 的临时商城、独立会话库和真实模型，验证跨登录方案与临时条件。 */
const { chromium } = require(process.env.PW || 'playwright')
const chatResponse = require('./chat-response.cjs')
const assert = require('node:assert/strict')
const api = process.env.REMOTE
const agent = 'http://127.0.0.1:'+process.env.AGPORT
const origin = 'http://127.0.0.1:5173'
assert.match(api,/^http:\/\/127\.0\.0\.1:\d+$/)
assert.match(agent,/^http:\/\/127\.0\.0\.1:\d+$/)

async function session(browser) {
  const page = await browser.newPage()
  page.setDefaultTimeout(30000)
  const login = await page.request.post(api+'/api/user/account/login',{data:{username:'journey_buyer',password:process.env.TEST_PASS}})
  assert.equal(login.status(),200)
  await page.route(origin+'/api/**', async route=>{
    const path = new URL(route.request().url()).pathname
    const response = await chatResponse.fetch(route,{url:(path.startsWith('/api/user/agent/') ? agent : api)+path, timeout:45000})
    return route.fulfill({response})
  })
  const click = name => page.getByRole('button',{name,exact:true}).last().click()
  const ask = async text => {
    const input=page.getByLabel('向购物助手提问')
    await input.fill(text)
    const reply=page.waitForResponse(r=>r.url().endsWith('/agent/chat'),{timeout:45000})
    await input.press('Enter')
    const res=await chatResponse(await reply)
    assert.equal(res.status(),200)
    const row=await res.json()
    console.log(row.tools.join(' -> '),row.stop_reason,row.plan_memory?.operation || '-')
    await page.waitForFunction(()=>!document.querySelector('input[aria-label="向购物助手提问"]').disabled)
    return row
  }
  const plan = async () => {
    const res = await page.request.post(agent+'/api/user/agent/plan',{data:{}})
    assert.equal(res.status(),200)
    return res.json()
  }
  await page.goto(origin)
  await click('打开 AI 购物助手')
  return {page,click,ask,plan}
}

async function check(browser) {
  const a=await session(browser)
  const first=await a.ask('预算8000元，内存至少16GB，只要Windows笔记本，推荐一台')
  assert.ok(first.products.length && first.savable.conditions.filters.some(c=>c.field==='os' && c.value==='Windows'))
  const save=await a.ask('请帮我记住这份选购方案，下次也要用')
  assert.equal(save.plan_memory?.operation,'save')
  assert.equal(await a.plan(),null)
  await a.click('确认保存方案')
  await a.page.getByText('已保存，30 天内可跨对话使用。',{exact:true}).waitFor()
  const original=await a.plan()
  assert.equal(original.conditions.budget_yuan,8000)
  assert.equal(original.conditions.filters.find(c=>c.field==='ram_gb').value,16)
  console.log('PASS 保存须经本人确认')
  await a.page.close()

  const b=await session(browser)
  const row=await b.ask('按我保存的选购方案推荐一款，这次预算改为6500元，其他条件不变')
  assert.equal(row.plan_memory?.operation,'apply')
  assert.equal(row.plan_memory.conditions.budget_yuan,6500)
  assert.ok(row.plan_memory.inherited.includes('filters'))
  assert.ok(row.products.length && row.products.every(c=>c.yuan<=6500 && c.specs.os.startsWith('Windows')))
  await b.page.getByText('本次筛选 · 原方案未改动',{exact:true}).waitFor()
  assert.deepEqual(await b.plan(),original)
  console.log('PASS 跨登录复用，临时预算不覆盖长期方案')
  await b.click('新对话')
  const view=await b.ask('我保存的选购方案里预算是多少？')
  assert.equal(view.plan_memory?.operation,'view')
  assert.equal(view.plan_memory.conditions.budget_yuan,8000)
  const pending=await b.ask('忘掉我保存的选购方案吧')
  assert.equal(pending.plan_memory?.operation,'forget')
  assert.deepEqual(await b.plan(),original)
  await b.click('确认删除并新建对话')
  await b.page.getByText('已删除保存的方案，已开启新对话。',{exact:true}).waitFor()
  assert.equal(await b.plan(),null)
  const missing=await b.ask('继续按已保存方案推荐一台电脑')
  assert.equal(missing.stop_reason,'empty')
  assert.ok(!missing.products.length && !missing.savable)
  console.log('PASS 查看原方案、删除前核对、删除后不可恢复')
}
;(async()=>{
  const browser=await chromium.launch({channel:'chrome',headless:true})
  try {await check(browser)} finally {await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1})
