// 运行前需有 Playwright。所有页面和 API 响应都在内存构造，不访问业务系统。
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const html = fs.readFileSync(path.resolve(__dirname, '../backend/web/index.html'), 'utf8')

async function check (browser) {
  const page = await browser.newPage({ serviceWorkers: 'block' })
  page.setDefaultTimeout(6000)
  let deny = false
  const seen = [], errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (url.origin !== 'https://customer.invalid') return route.abort()
    const p = url.pathname
    if (p === '/' && route.request().isNavigationRequest()) return route.fulfill({ contentType: 'text/html', body: html })
    if (p.startsWith('/api/customer/')) {
      const id = p.split('/').pop()
      seen.push(id)
      if (deny) return route.fulfill({ status: 403, json: { error: '模拟拒绝' } })
      return route.fulfill({ json: {
        customer: { id, name: '测试客户' + id }, appts: [], followups: [], deposits: [], measures: [],
        binds: [], logs: [], points_log: [], 跟进顾问: [],
        calls: [{ id: 'REC' + id, status: '完成', text: '测试逐字稿' + id }]
      } })
    }
    if (p === '/api/call-upload') return route.fulfill({ json: { ok: true, 说明: '合成排队' } })
    return p.startsWith('/api/') ? route.fulfill({ json: {} }) : route.abort()
  })
  const main = page.locator('#main')
  const openAudio = async () => {
    await page.click('[data-tab="通话录音"]')
    await page.locator('#callPrivateRows details summary').first().click()
    await page.locator('#callPrivateRows pre').first().waitFor()
  }
  await page.goto('https://customer.invalid/#cust/C11')
  await openAudio()
  assert.match(await main.textContent(), /测试逐字稿C11/)
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')))
  assert.doesNotMatch(await main.textContent(), /测试逐字稿/)
  assert.equal(await page.locator('#callFile').isDisabled(), true)
  assert.equal(await page.locator('#callUp').isDisabled(), true)
  const n = seen.length
  await page.click('#reloadCalls')
  await page.locator('#callPrivateRows details summary').first().click()
  assert.equal(seen.length, n + 1)
  assert.equal(await page.locator('#callFile').isDisabled(), false)
  assert.equal(await page.locator('#callUp').isDisabled(), false)
  deny = true
  await page.click('[data-tab="跟进记录"]')
  await main.getByText('模拟拒绝', { exact: false }).first().waitFor()
  assert.doesNotMatch(await main.textContent(), /测试逐字稿/)
  deny = false
  await page.evaluate(() => view('cust', 'C11'))
  await openAudio()
  await page.setInputFiles('#callFile', { name: 'sample.wav', mimeType: 'audio/wav', buffer: Buffer.from('fixture') })
  await page.selectOption('#callCh', { index: 1 })
  await page.click('#callUp')
  await page.waitForFunction(() => document.getElementById('callMsg')?.textContent === '合成排队')
  await page.evaluate(() => view('cust', 'C12'))
  const after = seen.length
  // 等待上传结果的延迟刷新窗口结束，不能再访问旧客户。
  await page.waitForTimeout(1800)
  assert.equal(seen.length, after)
  assert.equal(seen.at(-1), 'C12')
  assert.match(await main.textContent(), /测试客户C12/)
  assert.doesNotMatch(await main.textContent(), /测试逐字稿C11/)
  assert.deepEqual(errors, [])
}

;(async () => {
  const opts = process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {}
  const browser = await chromium.launch(opts)
  try { await check(browser) } finally { await browser.close() }
  console.log('客户录音切换检查通过')
})().catch(e => { console.error(e); process.exitCode = 1 })
