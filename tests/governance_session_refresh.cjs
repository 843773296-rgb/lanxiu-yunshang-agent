// 在本地模拟身份服务及业务接口。禁用真实请求，浏览器仅加载应用内嵌页。
const { chromium } = require('playwright')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const html = fs.readFileSync(path.join(__dirname, '../backend/web/index.html'), 'utf8')

async function test(browser, kind) {
  const page = await browser.newPage({ serviceWorkers: 'block' })
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  page.setDefaultTimeout(5000)
  let user = null, code = 200, reads = 0
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (url.hostname !== 'fixture.invalid') return route.abort()
    if (url.pathname === '/host') return route.fulfill({ contentType: 'text/html',
      body: '<iframe title="管理" src="/?embed=ai-governance#' + kind + '"></iframe>' })
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html })
    if (url.pathname === '/api/me') {
      reads++
      return route.fulfill({ status: user ? 200 : 401, json: user || {} })
    }
    if (!url.pathname.startsWith('/api/')) return route.abort()
    if (code !== 200) return route.fulfill({ status: code, json: { error: '无访问权限' } })
    return route.fulfill({ json: {
      rows: [], 工具: [], 改动: [], 服务: [], 类型们: [], 状态们: [], 各状态: {}, 场景: [],
      分组: [], 状态: [], total: 0, page: 1, per: 20
    } })
  })
  await page.goto('https://fixture.invalid/host')
  const frame = page.frameLocator('iframe')
  const retry = frame.getByRole('button', { name: '重试', exact: true })
  const identity = frame.locator('.gov-identity')
  await retry.waitFor()
  assert.equal(await identity.count(), 0)
  user = { name: '演练人员一', role: '总部运营' }
  await retry.click()
  await identity.waitFor()
  assert.match(await identity.textContent(), /演练人员一.*总部运营/)
  code = 401
  await page.frames()[1].evaluate(() => 重试载入())
  await retry.waitFor()
  assert.equal(await identity.count(), 0)
  user = { name: '演练人员二', role: '顾问' }
  code = 200
  await retry.click()
  await identity.waitFor()
  assert.match(await identity.textContent(), /演练人员二.*顾问/)
  assert.doesNotMatch(await frame.locator('#main').textContent(), /演练人员一/)
  code = 403
  await page.frames()[1].evaluate(() => 重试载入())
  await retry.waitFor()
  assert.equal(await identity.count(), 0)
  assert.ok(reads >= 5)
  assert.deepEqual(errors, [])
  await page.close()
}

;(async () => {
  const browser = await chromium.launch(process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {})
  try {
    for (const page of ['skills', 'kbissues', 'mcp']) await test(browser, page)
  } finally { await browser.close() }
  console.log('三类治理页重试身份已核对')
})().catch(error => { console.error(error); process.exitCode = 1 })
