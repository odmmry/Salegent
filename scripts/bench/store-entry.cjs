// 两个 Vite 生产构建目录。Chromium 冷启动，离线给出相同空目录，按实际加载的唯一文件计量。
const { chromium } = require(process.env.PW || 'playwright')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { gzipSync } = require('node:zlib')
const assert = require('node:assert/strict')

async function visit(browser, dir, fail = false) {
  const page = await browser.newPage()
  page.setDefaultTimeout(7000)
  const files = new Map()
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  const snapshot = () => ({
    files:[...files.keys()].sort(),
    jsBytes:[...files.values()].reduce((a,b) => a+b.length, 0),
    jsGzipBytes:[...files.values()].reduce((a,b) => a+gzipSync(b).length, 0),
  })
  try {
    await page.route('**/*', async route => {
      const { pathname } = new URL(route.request().url())
      if (pathname === '/') return route.fulfill({path:join(dir, 'index.html')})
      if (pathname === '/api/user/account/me') return route.fulfill({json:{code:1, data:null}})
      if (pathname === '/api/user/product/storefront')
        return route.fulfill({json:{code:1,data:{categories:[], templates:{}, groups:[]}}})
      if (!/^\/assets\/[\w.-]+\.(js|css)$/.test(pathname)) return route.abort()
      if (fail && /ShoppingAssistant-.*\.js$/.test(pathname)) return route.abort('connectionreset')
      const path = join(dir, pathname)
      if (pathname.endsWith('.js')) files.set(pathname, readFileSync(path))
      return route.fulfill({path})
    })
    await page.goto('http://127.0.0.1/')
    const launcher = page.getByRole('button',{name:'打开 AI 购物助手'})
    await launcher.waitFor()
    await page.waitForLoadState('networkidle')
    const initial = snapshot()
    await launcher.click()
    if (fail) {
      await page.getByText(/助手加载失败/).waitFor()
      await page.getByLabel('搜索商品').fill('笔记本')
      assert.deepEqual(errors, [])
      return true
    }
    await page.getByLabel('向购物助手提问').waitFor()
    await page.waitForLoadState('networkidle')
    const opened = snapshot()
    assert.deepEqual(errors, [])
    return {initial, opened}
  } finally { await page.close() }
}

async function main() {
  const browser = await chromium.launch()
  try {
    const before = await visit(browser, process.argv[2])
    const after = await visit(browser, process.argv[3])
    assert.ok(!after.initial.files.some(f => f.includes('ShoppingAssistant-')))
    assert.ok(after.opened.files.some(f => f.includes('ShoppingAssistant-')))
    assert.ok(after.initial.jsGzipBytes < before.initial.jsGzipBytes)
    const failureIsolated = await visit(browser, process.argv[3], true)
    console.log(JSON.stringify({chromium:browser.version(), node:process.version, before, after, failureIsolated}, null, 2))
  } finally { await browser.close() }
}
main().catch(e => { console.error(e); process.exitCode = 1 })
