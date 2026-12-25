/** 隔离浏览器验收。使用本机员工会话，所有知识写入均指向临时库。 */
const { chromium } = require(process.env.PW || 'playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const remote = process.env.KNOWLEDGE_TEST
assert.match(remote, /^http:\/\/127\.0\.0\.1:\d+$/)
const origin = process.env.SALEGENT_KB_PREVIEW==='1' ? 'http://127.0.0.1:4173' : 'http://127.0.0.1:5173'
async function run() {
  const browser = await chromium.launch({channel:'chrome',headless:true})
  try {
    const page=await browser.newPage({viewport:{width:1370,height:960}})
    page.setDefaultTimeout(12000)
    page.on('pageerror',e=>console.error('浏览器错误',e.message))
    page.on('console',entry=>{if(entry.type()==='warning') console.warn(entry.text().slice(0,180))})
    page.on('dialog',d=>d.accept())
    const store=process.env.SALEGENT_STORE_URL || origin
    assert.match(store, /^http:\/\/127\.0\.0\.1:\d+$/)
    await page.route(origin+'/api/**',async route=>{
      const u = new URL(route.request().url())
      const target=u.pathname.startsWith('/api/admin/knowledge') ? remote : store
      await route.fulfill({response:await route.fetch({url:target+u.pathname+u.search})})
    })
    const click = (name, scope=page)=>scope.getByRole('button',{name,exact:true}).click()
    const dialog=page.locator('dialog[open]')
    const row=id=>page.locator('article.row').filter({hasText:'#'+id})
    await page.goto(origin+'/admin/prices')
    await page.getByLabel('员工账号').fill('admin')
    await page.locator('input[type=password]').first().fill(process.env.SALEGENT_TEST_STAFF_PASS ||
      fs.readFileSync('.tools/db/employee-admin','utf8').trim())
    const login=page.waitForResponse(r=>r.url().includes('/employees/login'))
    await click('进入工作台')
    assert.equal((await login).status(),200,'请用 SALEGENT_TEST_STAFF_PASS 指定当前本机管理员密码')
    await click('知识资料')
    const sources = page.locator('details.sources')
    await sources.locator('summary').click()
    await sources.locator('article').nth(4).waitFor({timeout:10000})
    assert.equal(await sources.locator('article').count(),5)
    await click('撤下',sources.locator('article').first())
    await sources.locator('article').first().getByText('已停用',{exact:true}).waitFor({timeout:6000})
    await sources.locator('summary').click()
    console.log("PASS 公开资料列表、管理员撤回、工作台即时停用")
    async function verifyAnswer(version) {
      // 检查独立查询端点读取的确实是刚审核的版本。该请求不携带浏览器凭证。
      const check=await fetch(remote+'/internal/v1/guides/search',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({product:'revit',release:'2099',platform:null,query:'安装目录磁盘空间',required:['storage']})
      })
      assert.equal(check.status,200)
      const {passages}=await check.json()
      if(version) {
        assert.ok(passages.some(row=>row.id.startsWith('kb_'+version+'_') && row.text.includes(version===2?'76 GB':'51 GB')))
        assert.ok(passages.every(row=>row.id.startsWith('kb_'+version+'_')))
      } else assert.deepEqual(passages,[])
      if(process.env.SALEGENT_KB_LIVE!=='1') return
      const result=await page.request.post(process.env.KNOWLEDGE_TEST_AGENT+'/api/user/agent/chat',{timeout:50000, data:{
        question:'Revit 2099 安装目录应该预留多少磁盘空间？',
        client_request_id:require('node:crypto').randomUUID().replaceAll('-','')
      }})
      assert.equal(result.status(),200)
      const data=await result.json()
      const ids=(data.evidence||[]).map(d=>d.id)
      console.log('顾客查询',data.stop_reason,ids)
      if (version) {
        assert.ok(ids.includes('kb_'+version+'_0'))
        assert.ok(ids.every(id=>id.startsWith('kb_'+version+'_')))
        assert.ok(data.answer.includes(version===2?'76 GB':'51 GB'))
      } else {
        assert.deepEqual(ids,[])
        assert.equal(data.stop_reason,'clarify')
      }
    }
    const future=new Date(Date.now()+30*86400000).toISOString().slice(0,10)
    for (const i of [1,2]) {
      await click('＋ 新增资料')
      await dialog.getByLabel('软件版本').fill('2099')
      await dialog.getByLabel('核对日期').fill('2020-01-01')
      await dialog.getByLabel('失效日期').fill(future)
      await dialog.getByLabel('资料标题').fill('隔离演练 '+i)
      await dialog.getByLabel('厂商原文链接').fill('https://www.autodesk.com/')
      const upload=dialog.locator('input[type=file]')
      assert.equal(await upload.getAttribute('accept'),'.md,.txt')
      if(i===1) {
        await upload.setInputFiles({name:'unsupported.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-')})
        await dialog.getByText(/请选择不超过 80 KB/).waitFor()
        assert.equal(await dialog.locator('textarea').inputValue(),'')
      }
      await upload.setInputFiles({name:i===1?'sample.md':'sample.txt',mimeType:i===1?'text/markdown':'text/plain',
        buffer:Buffer.from('## 安装空间\nRevit 2099 模拟环境的安装目录应预留 '+(i===1?'51':'76')+' GB 磁盘空间。\n\n## 预留\n还需预留项目空间。')})
      await click('提交构建')
      await click('核对资料',row(i))
      await dialog.locator(".chunk").last().waitFor()
      assert.equal(await dialog.locator('.chunk').count(),2)
      await dialog.getByText('复用 '+(i-1)+' 条',{exact:false}).waitFor()
      if(i===2) await dialog.getByText('对照当前版本 #1').waitFor()
      await click('审核发布',dialog)
      await row(i).getByText('生效中').waitFor()
      console.log('发布版本',i)
      await verifyAnswer(i)
    }
    await click('查看详情',row(1))
    await click('恢复此版本',dialog)
    await row(1).getByText('生效中').waitFor()
    await verifyAnswer(1)
    await click('查看详情',row(1))
    await click('撤下',dialog)
    await row(1).getByText('历史版本').waitFor()
    assert.equal(await page.locator('.row .live').count(),0)
    await verifyAnswer(0)
    console.log('回退与撤下通过')
    const panel=page.locator('.service-library')
    async function publishService(kind, title, body) {
      await click('＋ 新增商城资料', panel)
      await dialog.getByLabel('资料类型').selectOption(kind)
      await dialog.getByLabel('资料编号').fill('test-'+kind)
      await dialog.getByLabel('核对日期').fill('2024-01-01')
      await dialog.getByLabel('失效日期').fill('2099-01-01')
      await dialog.getByLabel(kind==='faq'?'常见问题':'资料标题').fill(title)
      if(kind==='case') {
        await dialog.getByText('从脱敏记录中提炼案例').click()
        await dialog.getByLabel('脱敏记录').fill(body)
        await click('按字段整理',dialog)
        await dialog.getByText(/摘录自非空行/).waitFor()
        assert.equal(await dialog.getByLabel('核对后的正文').inputValue(),body)
      } else await dialog.getByLabel('完整答案').fill(body)
      await click('预览分块',dialog)
      await dialog.getByText('预览 · '+(kind==='case'?4:1)+' 个检索片段').waitFor()
      await click('提交构建',dialog)
      const item=page.locator('article.row').filter({hasText:title})
      await click('核对资料',item)
      if(kind==='case') await dialog.getByText('命中片段时返回的完整正文').waitFor()
      await click('审核发布',dialog)
      await item.getByText('生效中').waitFor()
    }
    const caseBody='问题：退货物流未更新\n原因：网点漏扫\n排查：核实揽件记录\n处理：补录物流信息'
    await publishService('case','内部物流排查',caseBody)
    await panel.getByLabel('员工检索').fill('漏扫')
    await click('检索',panel)
    await panel.getByText('内部物流排查').waitFor()
    assert.ok((await panel.innerText()).includes('补录物流信息'))
    async function search() {
      const res=await fetch(remote+'/internal/v1/support/search',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({query:'退货物流'})})
      assert.equal(res.status,200)
      return res.json()
    }
    assert.deepEqual(await search(),[])
    const answer='请在退货详情中查看物流记录。'
    await publishService('faq','退货物流在哪看？',answer)
    assert.deepEqual((await search()).map(r=>r.text),[answer])
    console.log('PASS 案例整理、预览、发布、回读与顾客问答隔离')
  } finally { await browser.close() }
}
run().catch(err=>{console.error(err.message);process.exitCode=1})
