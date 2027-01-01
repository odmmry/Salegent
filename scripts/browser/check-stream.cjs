/** 仅由 check-stream-local.py 创建临时服务后调用。 */
const {chromium} = require(process.env.PW || 'playwright')
const assert = require('node:assert/strict')
const url = process.env.STREAM_WEB
assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/)

async function run() {
  const browser = await chromium.launch({channel:'chrome', headless:true})
  try {
    const page = await browser.newPage()
    page.setDefaultTimeout(7500)
    const errors = [], visits = []
    page.on('pageerror',e=>errors.push(e.message))
    page.on('request',req=>{
      if (req.url().includes('/agent/')) visits.push(req.url())
    })
    const button = name=>page.getByRole('button',{name,exact:true})
    const input = page.getByLabel('向购物助手提问')
    const draft = page.locator('.draft')
    const final = page.locator('.log .bubble:not(.mine):not(.draft)').last()
    async function send(text) {
      await input.fill(text)
      const start = Date.now()
      await input.press('Enter')
      return start
    }
    async function finished() {
      await page.locator('.composer input:enabled').waitFor()
      assert.match(await final.textContent(), /你好！想看什么？/)
      assert.equal(await draft.count(),0)
      assert.equal(await page.evaluate(()=>sessionStorage.getItem('salegent.pendingRun')),null)
    }
    await page.goto(url)
    await button('打开 AI 购物助手').click()
    const start = await send('首句测试')
    await draft.waitFor()
    const first = Date.now()-start
    assert.equal((await draft.innerText()).trim(),'你好！')
    assert.ok(await button('停止生成').isEnabled())
    await finished()
    const end = Date.now()-start
    assert.ok(end-first>500)
    const timing = await page.evaluate(()=>['feedback','text','complete'].map(
      stage=>performance.getEntriesByName('salegent.chat.'+stage,'measure').at(-1)?.duration))
    assert.ok(timing[0]<=timing[1] && timing[2]-timing[1]>500, JSON.stringify(timing))
    console.log('模拟流，首句',first,'ms，完整回复',end,'ms')
    await send('停止测试')
    await draft.waitFor()
    await button('停止生成').click()
    await page.getByText('已停止生成。',{exact:true}).waitFor()
    assert.equal(await input.inputValue(),'停止测试')
    await button('新对话').click()
    await send('刷新测试')
    await draft.waitFor()
    assert.doesNotMatch(await page.evaluate(()=>JSON.stringify(sessionStorage)),/刷新测试|你好/)
    await page.reload()
    await button('打开 AI 购物助手').click()
    await finished()
    assert.equal(await page.locator('.mine').count(),1)
    assert.match((await page.locator('.mine').innerText()),/刷新测试/)
    assert.ok(visits.some(u=>u.endsWith('/events?after=0')))
    // 在第一个完整事件后强制关闭一次读取，服务器仍然真实运行。
    await page.evaluate(()=>{
      const real = window.fetch.bind(window)
      window.fetch = async (...args)=>{
        const res = await real(...args)
        if (!res.url.endsWith('/agent/chat')) return res
        window.fetch = real
        const reader = res.body.getReader()
        const decoder = new TextDecoder()
        let frames = ''
        return new Response(new ReadableStream({
          async pull(controller) {
            const {done,value} = await reader.read()
            if (done) return controller.close()
            controller.enqueue(value)
            frames += decoder.decode(value,{stream:true})
            if (frames.includes('id: 1\n') && frames.endsWith('\n\n')) {
              controller.close()
              await reader.cancel()
            }
          }
        }),{headers:res.headers})
      }
    })
    await send('断线测试')
    await finished()
    assert.ok(visits.some(u=>u.endsWith('/events?after=1')))
    await send('把预算改成六千')
    await page.getByText('正在更新选购条件',{exact:true}).waitFor()
    await page.locator('.composer input:enabled').waitFor()
    assert.doesNotMatch(await page.locator('.log').innerText(), /不可展示|budget_yuan|private/)
    assert.equal(visits.filter(u=>u.endsWith('/agent/chat')).length,5)
    assert.deepEqual(errors,[])
    console.log('PASS 逐句展示、停止、首轮刷新、断线续接和工具进度')
  } finally { await browser.close() }
}
run().catch(e=>{ console.error(e); process.exitCode=1 })
