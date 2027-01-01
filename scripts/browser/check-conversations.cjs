/** 登录态历史切换、多个标签页和删除。只允许对本机临时测试服务运行。 */
const { chromium } = require(process.env.PW || 'playwright')
const chatResponse = require('./chat-response.cjs')
const assert = require('node:assert/strict')
const replay = process.env.ADJUSTMENTS_REPLAY
assert.match(replay, /^http:\/\/127\.0\.0\.1:\d+$/)
async function run() {
  const browser = await chromium.launch({channel:'chrome',headless:true})
  try {
    const ctx = await browser.newContext({viewport:{width:1280,height:900}})
    const url = 'http://127.0.0.1:5173'
    await ctx.addCookies([{name:'SALEGENT_ACCESS',value:'fixture',url}])
    await ctx.route('**/api/user/account/me',route=>route.fulfill({json:{code:1,data:{id:93,username:'测试顾客'}}}))
    await ctx.route('**/api/user/agent/**', async route=>{
      const response = await chatResponse.fetch(route,{url:replay+new URL(route.request().url()).pathname})
      await route.fulfill({response})
    })
    const errors = []
    const button = (page,name)=>page.getByRole('button',{name,exact:true})
    const input = page=>page.getByLabel('向购物助手提问')
    async function open() {
      const page = await ctx.newPage()
      page.setDefaultTimeout(8000)
      page.on('pageerror',e=>errors.push(String(e)))
      await page.goto(url)
      await button(page,'打开 AI 购物助手').click()
      await button(page,'历史对话').waitFor()
      return page
    }
    async function send(page,text,code=200) {
      await input(page).fill(text)
      const response = page.waitForResponse(r=>r.url().endsWith('/agent/chat'))
      await input(page).press('Enter')
      assert.equal((await chatResponse(await response)).status(),code)
      await page.locator('.composer input:enabled').waitFor()
    }
    const a = await open()
    await send(a,'给妈妈买手表')
    await button(a,'新对话').click()
    await send(a,'自己用的电脑')
    const b = await open()
    for (const page of [a,b]) {
      await button(page,'历史对话').click()
      await page.locator('.entry .title').filter({hasText:'给妈妈买手表'}).click()
      await page.locator('.mine').filter({hasText:'给妈妈买手表'}).waitFor()
      assert.doesNotMatch(await page.locator('.log').innerText(),/自己用的电脑/)
    }
    await send(a,'手表要粉色')
    await send(b,'把第一个放进购物车',409)
    await b.getByText(/这段对话已在其他页面更新/).waitFor()
    assert.equal(await input(b).inputValue(),'把第一个放进购物车')
    assert.match(await b.locator('.log').innerText(),/手表要粉色/)
    await b.reload()
    await button(b,'打开 AI 购物助手').click()
    await b.locator('.mine').filter({hasText:'手表要粉色'}).waitFor()
    await b.setViewportSize({width:360,height:760})
    await button(b,'历史对话').click()
    await button(b,'删除对话 给妈妈买手表').click()
    await button(b,'取消').click()
    await button(b,'删除对话 给妈妈买手表').click()
    await button(b,'确认删除').click()
    await b.locator('.intro').waitFor()
    await button(b,'历史对话').click()
    await b.locator('.entry .title').filter({hasText:'自己用的电脑'}).waitFor()
    assert.equal(await b.locator('.entry').count(),1)
    assert.deepEqual(errors,[])
    console.log('PASS 独立对话、历史切换、冲突刷新与草稿、页面恢复、取消删除、确认删除')
  } finally { await browser.close() }
}
run().catch(e=>{console.error(e);process.exitCode=1})
