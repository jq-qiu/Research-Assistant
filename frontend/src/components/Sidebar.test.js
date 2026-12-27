import { createApp } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import Sidebar from './Sidebar.vue'

const mounts = []
afterEach(() => {
  for (const { app, node } of mounts) { app.unmount(); node.remove() }
  mounts.length = 0
})

function mount(props = {}) {
  const node = document.createElement('div')
  document.body.append(node)
  const app = createApp(Sidebar, {
    samples: new Map(), recent: [], selected: '', tableName: t => t?.name || '',
    historyOpen: true, ...props,
  })
  app.mount(node)
  mounts.push({ app, node })
  return node
}

describe('Sidebar', () => {
  it('渲染最近会话与活动项', () => {
    const node = mount({
      recent: [{ run_id: 'a1', question: '七月转化率', dataset: 'segments', status: 'completed', rounds: 2 }],
      selected: 'a1', tableName: () => '访客转化',
    })
    const link = node.querySelector('nav a')
    expect(link.getAttribute('href')).toBe('#a1')
    expect(link.getAttribute('aria-current')).toBe('page')
    expect(link.textContent).toContain('七月转化率')
    expect(link.textContent).toContain('访客转化 · 2 轮')
  })

  it('空列表提示与未完成状态后缀', () => {
    expect(mount({}).querySelector('nav p').textContent).toBe('会话记录会保存在这里')
    const node = mount({ recent: [{ run_id: 'b', question: 'q', dataset: 'd', status: 'failed', rounds: 1 }] })
    expect(node.querySelector('nav small').textContent).toContain('分析失败')
  })

  it('点击新建会话触发事件', () => {
    let fired = 0
    const node = mount({ onNew: () => { fired++ } })
    node.querySelector('#new').click()
    expect(fired).toBe(1)
  })

  it('折叠状态与 toggle 事件', async () => {
    let next = null
    const node = mount({ historyOpen: false, 'onUpdate:historyOpen': v => { next = v } })
    const details = node.querySelector('#history-panel')
    expect(details.open).toBe(false)
    details.open = true
    details.dispatchEvent(new Event('toggle'))
    expect(next).toBe(true)
  })
})
