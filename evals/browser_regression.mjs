// 由 ego-browser 传入专用测试标签。只访问本机隔离服务，保留浏览器缓存。
export async function checkWorkbench(page) {
  const root = 'http://127.0.0.1:18747/'
  const assert = (ok, message) => { if (!ok) throw new Error(message) }
  const visible = async text => {
    await page.waitForFunction(value => document.body.innerText.includes(value), text, { timeout: 15000 })
    const snapshot = await page.snapshot({ scope: 'full_page' })
    assert(snapshot.includes(text), '页面缺少 ' + text)
  }
  const message = "textarea[aria-label='会话消息']"
  await page.goto(root + 'previous')
  await visible('legacy-script')
  await page.goto(root)
  await visible('开始分析')
  assert(await page.evaluate(() => [...document.scripts].some(s => /\/assets\/.*\.js\?v=/.test(s.src))), '未使用版本脚本')
  await page.fill("textarea[aria-label='分析问题']", '等待取消 七月转化率')
  await page.click("loc=role:button[name='开始分析']")
  await visible('进度连接已断开')
  await page.waitForFunction(async () => (await (await fetch('/reconnected')).text()) === 'yes',
    undefined, { timeout: 15000 })
  const original = await page.url()
  await page.reload()
  await visible('停止分析')
  await page.click("loc=role:button[name='停止分析']")
  await visible('本轮未写入分析记忆')
  await page.fill(message, '模拟失败 七月转化率')
  await page.click("button[aria-label='发送追问']")
  await visible('可恢复本轮或发送新问题')
  await page.fill(message, '七月转化率')
  await page.press(message, 'Enter')
  await visible('4.6%')
  await page.reload()
  await visible('4.6%')
  assert(original === await page.url(), '会话地址发生变化')
  const titles = await page.evaluate(() => [...document.querySelectorAll('article')].map(turn =>
    turn.querySelector('details').open ? '仍展开' : turn.querySelector('h3').innerText))
  assert(titles.join(',') === '已取消,分析失败,分析报告', '轮次或展开状态不符 ' + titles)
  console.log('旧缓存升级、SSE 断线续传、刷新、取消、失败和同会话重新提问均通过', titles)
}

// 配合 browser_fixture.py --window 验证暂停归因后的报告及引用。
export async function checkWindowReport(page) {
  await page.goto('http://127.0.0.1:18747/')
  console.log((await page.snapshot({ scope: 'full_page' })).slice(0, 180))
  await page.selectOption("select[aria-label='数据表']", 'olist-rates')
  await page.fill("textarea[aria-label='分析问题']",
    '2018年8月比7月，已签收且有商品明细的订单中多件订单占比上升了吗？商品件数大于1件，按买家州调查。')
  await page.click("loc=role:button[name='开始分析']")
  await page.waitForFunction(() => document.body.innerText.includes('窗口待核实'), undefined, { timeout: 15000 })
  const report = await page.evaluate(() => document.querySelector('.report').innerText)
  for (const expected of ['结论', '+16.667', '暂停整月归因', '1/1 → 1/2，比率下降']) {
    if (!report.includes(expected)) throw new Error('窗口报告缺少 ' + expected)
  }
  console.log((await page.snapshot({ scope: 'full_page' })).slice(-900))
  if (report.includes('贡献')) throw new Error('窗口敏感时仍然交付了归因')
  console.log('整月上涨、共同窗口下降，报告已暂停归因')
}

// 配合 browser_fixture.py 验证防重入：连续点击与回车不会创建第二个 run。
export async function checkDuplicateSubmit(page) {
  const root = 'http://127.0.0.1:18747/'
  const assert = (ok, message) => { if (!ok) throw new Error(message) }
  await page.goto(root)
  await page.waitForFunction(() => document.body.innerText.includes('开始分析'), undefined, { timeout: 15000 })
  const before = await page.evaluate(async () => (await (await fetch('/api/sessions')).json()).length)
  await page.fill("textarea[aria-label='分析问题']", '等待取消 七月转化率')
  await page.click("loc=role:button[name='开始分析']")
  // 第二次点击发生在同一轮请求返回前；按钮此时应处于禁用态，且 submit 自身也有 busy 锁。
  await page.evaluate(() => {
    const button = document.getElementById('start')
    button.click()
    button.click()
  })
  await page.waitForFunction(() => document.body.innerText.includes('停止分析'), undefined, { timeout: 15000 })
  await new Promise(resolve => setTimeout(resolve, 1200))
  const after = await page.evaluate(async () => (await (await fetch('/api/sessions')).json()).length)
  assert(after === before + 1, '重复点击创建了多余任务：' + before + ' -> ' + after)
  console.log('重复点击未产生第二个任务', before, '->', after)
}
