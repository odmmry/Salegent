/** 本机匿名验收。只查询商品与加购预览，绝不点击交易按钮。 */
const {chromium} = require(process.env.PW || 'playwright')
const chatResponse = require('./chat-response.cjs')
const assert = require('node:assert/strict')
async function run() {
  const browser = await chromium.launch({channel:'chrome',headless:true})
  try {
    const page=await browser.newPage({viewport:{width:1330,height:950}})
    page.setDefaultTimeout(45000)
    const replay=process.env.ADJUSTMENTS_REPLAY
    let nearExpiry=false
    if(replay) {
      assert.match(replay,/^http:\/\/127\.0\.0\.1:\d+$/)
      // 独立测试服务同时提供模拟上游与脱敏轨迹。测试时绝不回落到真实模型。
      for(const pattern of ['**/api/user/agent/**','http://127.0.0.1:19095/traces/**']) {
        await page.route(pattern,async route=>{
          const path=new URL(route.request().url()).pathname
          const response=await chatResponse.fetch(route,{url:replay+path})
          const headers={...response.headers(),'access-control-allow-origin':'http://127.0.0.1:5173'}
          if(nearExpiry && path.endsWith('/history')) headers['x-salegent-selection-ttl-ms']='400'
          await route.fulfill({response,headers})
        })
      }
    }
    if(!replay) await page.route('**/api/user/agent/chat', async route=>{
      await route.fulfill({response:await chatResponse.fetch(route,{timeout:45000})})
    })
    await page.goto('http://127.0.0.1:5173')
    await page.getByRole('button',{name:'打开 AI 购物助手',exact:true}).click()
    if(replay) {
      const input=page.getByLabel('向购物助手提问')
      await input.fill('测试上游故障')
      const response=page.waitForResponse(r=>r.url().endsWith('/api/user/agent/chat'))
      await input.press('Enter')
      const error=await chatResponse(await response)
      assert.equal(error.status(),503)
      assert.doesNotMatch(await error.text(),/402|余额|insufficient|sensitive/)
      assert.equal(error.headers()['retry-after'],'2')
      assert.equal(await input.inputValue(),'测试上游故障')
      assert.equal(await page.locator('.recovery button:disabled').count(),1)
      await page.locator('.shopping-panel').screenshot({path:'.tools/model-paused.png'})
      await page.locator('.trace summary').last().click()
      await page.getByText('HTTP 402 · 模型账户余额不足',{exact:true}).waitFor()
      assert.ok(!(await page.locator('.trace').last().innerText()).includes('sensitive'))
      const success=await turn(page.getByRole('button',{name:'重试这条消息'}))
      assert.equal(success.answer,'现在可以继续选购了。')
      assert.equal(await page.locator('.mine').count(),1)
      assert.equal(await page.locator('.recovery').count(),0)
      await page.locator('.trace summary').last().click()
      await page.getByText('模型调用成功，恢复服务',{exact:true}).waitFor()
      console.log('模拟 402 已定位，普通回复未暴露模型账户信息，手动重试恢复')
      await page.getByRole('button',{name:'新对话',exact:true}).click()
    }
    async function turn(action) {
      const pending=page.waitForResponse(r=>r.url().endsWith('/api/user/agent/chat'))
      if(typeof action==='string'){
        await page.getByLabel('向购物助手提问').fill(action)
        await page.getByLabel('向购物助手提问').press('Enter')
      }else await action.click()
      const response=await chatResponse(await pending)
      assert.equal(response.status(),200,'聊天接口异常，轨迹 '+response.headers()['x-trace-id'])
      const data=await response.json()
      console.log(data.stop_reason,data.tools,data.products.map(p=>p.sku))
      return data
    }
    async function reloadHistory() {
      await page.reload()
      const pending=page.waitForResponse(r=>r.url().endsWith('/api/user/agent/history'))
      await page.getByRole('button',{name:'打开 AI 购物助手',exact:true}).click()
      const response=await pending
      assert.equal(response.status(),200)
      assert.equal(response.headers()['cache-control'],'no-store')
      const {turns}=await response.json()
      assert.ok(turns.slice(0,-1).every(row=>!row.adjustments))
      return turns.at(-1)
    }
    const filter=await turn('8000以内，Windows 笔记本，内存至少16GB、硬盘至少1TB，重量不超过1.5公斤，给我推荐一款。')
    assert.equal(filter.stop_reason,'empty')
    assert.deepEqual(Object.fromEntries(filter.adjustments.map(o=>[o.field,o.value])),
        {budget_yuan:9499,weight_g:2270,ssd_label:512})
    if(replay) {
      nearExpiry=true
      assert.deepEqual((await reloadHistory()).adjustments,filter.adjustments)
      await page.getByText(/方案已过期。可以告诉我/).waitFor()
      assert.equal(await page.locator('.adjustments button:enabled').count(),0)
      nearExpiry=false
      assert.deepEqual((await reloadHistory()).adjustments,filter.adjustments)
      await page.locator('.adjustments button:enabled').first().waitFor()
      console.log('刷新后方案编号不变，模拟前端到期后按钮自动停用')
    }
    const button=page.getByRole('button',{name:/重量上限/})
    await button.waitFor()
    await page.locator('.shopping-panel').screenshot({path:'.tools/selection-options.png'})
    let next
    if(replay){
      const failed=page.waitForResponse(r=>r.url().endsWith('/api/user/agent/chat'))
      await button.click()
      const response=await chatResponse(await failed)
      assert.equal(response.status(),503)
      const original=response.request().postDataJSON()
      assert.ok(original.adjustment_id && original.continuation)
      const retried=page.waitForRequest(r=>r.url().endsWith('/api/user/agent/chat'))
      await page.getByRole('button',{name:'重试这条消息'}).click({trial:true})
      assert.equal(await page.locator('.mine').count(),2)
      const nextResponse=page.waitForResponse(r=>r.url().endsWith('/api/user/agent/chat'))
      await page.getByRole('button',{name:'重试这条消息'}).click()
      const retry=(await retried).postDataJSON()
      assert.deepEqual({...retry,client_request_id:original.client_request_id},original)
      assert.notEqual(retry.client_request_id,original.client_request_id)
      const result=await chatResponse(await nextResponse)
      assert.equal(result.status(),200)
      next=await result.json()
      assert.equal(next.products[0].sku,'SP-F16-2')
      console.log('已明确失败后手动重试保留会话和调整编号，使用新请求号')
    } else next=await turn(button)
    assert.equal(next.products.length,1)
    const [card]=next.products
    assert.ok(card.yuan<=8000 && card.specs.os.startsWith('Windows') && card.specs.ssd_label==='1TB'
      && +card.specs.weight_g<=2270 && +card.specs.ram_gb>=16 && card.stock>0)
    assert.ok(await button.isDisabled())
    const preview=await turn('就买这台，先核对配置')
    assert.equal(preview.action,'purchase')
    assert.equal(preview.products[0].sku,card.sku)
    if(replay) {
      const past=await reloadHistory()
      assert.equal(past.action,'purchase')
      await page.getByText(/历史预览，如需购买请重新核价/).waitFor()
      assert.equal(await page.locator('.adjustments, .shopping-panel .buy').count(),0)
      console.log('刷新后旧方案和加购预览均不可操作')
    }

    await page.getByRole('button',{name:'新对话',exact:true}).click()
    const multi=await turn('预算8000元以内，只要Windows笔记本，内存至少32GB，硬盘至少1TB，重量最多1.4公斤，推荐一款。')
    assert.equal(multi.stop_reason,'empty')
    assert.equal(multi.adjustments.length,3)
    assert.ok(multi.adjustments.every(r=>r.changes.length===2))
    const reranked=await turn('我优先保留重量上限，重新排一下，其他要求先不要改。')
    assert.equal(reranked.stop_reason,'empty')
    assert.match(reranked.adjustments[0].ranking_note,/保留重量上限/)
    assert.deepEqual(reranked.adjustments[0].changes.map(c=>c.field),['ram_gb','ssd_label'])
    assert.equal(await page.locator('.adjustments').first().locator('button:enabled').count(),0)
    const focus=await turn('再排一次，先保预算，再保重量。原来的要求别改。')
    assert.deepEqual(focus.adjustments[0].priority,['budget_yuan','weight_g'])
    assert.match(await page.locator('.adjustments strong').last().innerText(),/预算上限 → 重量上限/)
    if(replay) {
      await page.locator('.trace summary').last().click()
      await page.getByText(/优先保留预算上限 → 重量/).last().waitFor()
      await page.locator('.trace summary').last().click()
    }
    if(replay) {
      const restored=await reloadHistory()
      assert.deepEqual(restored.adjustments,focus.adjustments)
      await page.locator('.adjustments button:enabled').first().waitFor()
      assert.equal(await page.locator('.adjustments').count(),1)
      assert.match(await page.locator('.adjustments strong').innerText(),/预算上限 → 重量上限/)
      console.log('多次改口后刷新，仅最新排序可点击')
    }
    const choices=page.locator('.adjustments').last().locator('button')
    assert.ok((await choices.first().innerText()).includes('重量 ≤ 1,400 g'))
    const keepWeight=choices.filter({hasText:'最低存储空间'}).filter({hasText:'最低内存'})
    await keepWeight.waitFor()
    assert.ok((await keepWeight.innerText()).includes('重量 ≤ 1,400 g'))
    assert.ok(!multi.answer.includes('**') && !multi.answer.includes('更轻'))
    await page.locator('.shopping-panel').screenshot({path:'.tools/joint-options.png'})
    const revised=await turn(keepWeight)
    assert.equal(revised.products.length,1)
    const [light]=revised.products
    assert.ok(light.specs.os.startsWith('Windows') && light.yuan<=8000 && light.stock>0
      && +light.specs.weight_g<=1400 && +light.specs.ram_gb>=16 && light.specs.ssd_label==='512GB')
    assert.equal(await page.locator('.adjustments button:enabled').count(),0)
    const confirm=await turn('就要这款，看看加购确认')
    assert.equal(confirm.action,'purchase')
    assert.equal(confirm.products[0].sku,light.sku)
    console.log('单项和组合选择均已核价，未实际加购')
    if (replay && process.env.TEST_FOLLOWUP === '1') {
      await page.getByRole('button',{name:'新对话',exact:true}).click()
      const pair = await turn('8000 以内选两款笔记本，我也在意续航')
      assert.deepEqual(pair.products.map(p=>p.sku), ['SP-F16-2','SP-HP2-1'])
      const lookup = await turn('帮我只核对第二款的库存')
      assert.equal(lookup.products[0].sku, pair.products[1].sku)
      await turn('Inventor 安装需要多少空间？')
      const storage = await turn('2026')
      assert.equal(storage.evidence[0].id, 'inv_storage')
      await reloadHistory()
      const graphics = await turn('显存呢？')
      assert.equal(graphics.evidence[0].id, 'inv_gpu')
      await page.locator('.trace summary').last().click()
      await page.getByText('续接软件咨询', {exact:true}).last().waitFor()
      const preview = await turn('那买最初推荐的第一款')
      assert.equal(preview.action, 'purchase')
      assert.equal(preview.products[0].sku, pair.products[0].sku)
      assert.match(preview.warning, /续航/)
      await page.locator('.trace summary').last().click()
      await page.getByText(/推荐列表 · 第 1 款/).last().waitFor()
      console.log('PASS 单独查价、补版本、刷新后换主题查证、回到原列表第一款，待核实项仍保留')
    }
  } finally {await browser.close()}
}
run().catch(err=>{console.error(err.message);process.exitCode=1})
