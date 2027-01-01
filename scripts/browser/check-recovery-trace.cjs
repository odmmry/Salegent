/** 用临时 Vite 服务和隔离的无头浏览器验证开发轨迹。既不连商城，也不使用用户的浏览器。 */
const { chromium } = require(process.env.PW || 'playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const root = path.resolve(__dirname, '../../frontend')

async function run() {
  const { createServer } = await import(pathToFileURL(path.join(root, 'node_modules/vite/dist/node/index.js')))
  const virtualEntry = {
    name:'trace-test-root',
    resolveId(id){ if (id==='/__trace_entry.js') return id },
    load(id){ if (id==='/__trace_entry.js') return `
      import { createApp } from 'vue'
      import Trace from '/src/views/assistant/ReplyTrace.vue'
      createApp(Trace,{id:'${'f'.repeat(32)}'}).mount('#test')
    ` }
  }
  const server = await createServer({root, plugins:[virtualEntry], server:{host:'127.0.0.1', port:19517, strictPort:false, open:false, hmr:false}})
  let browser
  try {
    await server.listen()
    const origin = 'http://127.0.0.1:' + server.httpServer.address().port
    browser = await chromium.launch({headless:true})
    const page = await browser.newPage({viewport:{width:360,height:680}})
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const id = 'f'.repeat(32)
    let requests = 0
    await page.route('http://127.0.0.1:19095/traces/' + id, route => {
      requests++
      return route.fulfill({headers:{'Access-Control-Allow-Origin':origin},json:{id, steps:[
        {event:'chat_started'},
        {event:'salegent_llm_seconds', elapsed_ms:230},
        {event:'output_check', reason:'invalid_retry_scope', stage:'arguments', outcome:'retry', round:1, remaining:3},
        {event:'salegent_llm_seconds', elapsed_ms:150},
        {event:'read_resumed', count:1, pending:2},
        {event:'read_resume_result', count:1, remaining:1, outcome:'remaining'},
        {event:'repair_result', count:1, round:2, reason:'answered', outcome:'accepted'}
      ]}})
    })
    await page.route(origin+'/', route => route.fulfill({contentType:'text/html',body:`
      <meta charset="utf-8"><div id="test"></div>
      <script type="module" src="/__trace_entry.js"></script>`}))
    await page.goto(origin)
    const toggle = page.locator('summary')
    await toggle.waitFor({timeout:8000})
    assert.equal(requests,0)
    await toggle.click()
    await page.locator('.outcomes').waitFor({timeout:5000}).catch(async e => {
      console.error(requests, errors, await page.locator('#test').innerText())
      throw e
    })
    const text = await page.locator('#test').innerText()
    for (const phrase of ['2 次模型调用','剩余 1 项','本次补查 1 / 2 项','通过后续校验','超出待查范围']) {
      assert.ok(text.includes(phrase),phrase)
    }
    await toggle.click()
    await toggle.click()
    assert.equal(requests,1)
    assert.deepEqual(errors,[])
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    console.log('PASS 轨迹按需读取、补正与补查统计、折叠复用、360px 宽度')
  } finally {
    await browser?.close()
    await server.close()
  }
}
run().catch(error => {console.error(error);process.exitCode=1})
