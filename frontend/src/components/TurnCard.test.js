import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import TurnCard from './TurnCard.vue'

const mounts = []
afterEach(() => {
  for (const { app, node } of mounts) { app.unmount(); node.remove() }
  mounts.length = 0
})

function mount(turn, props = {}) {
  const node = document.createElement('div')
  document.body.append(node)
  const app = createApp(TurnCard, { turn, ...props })
  app.mount(node)
  mounts.push({ app, node })
  return node
}

const completedTurn = {
  question: '7 月比 6 月多件订单占比下降了吗？', summary: '', meta: '', calls: 0,
  terminal: true, status: 'completed',
  plan: { revision: 2, steps: [{ id: 'overall', status: 'completed' }, { id: 'groups', status: 'ready' }] },
  logs: [{ time: '0.1 s', text: '开始分析' }],
  report: {
    title: '分析报告', completed: true, answer: '变化 +1.000 个百分点。[1]',
    scope: '已签收订单\n命中条件 · 多件\n基准月 2018-06 · 调查月 2018-07',
    sections: null,
    evidence: [{
      id: 1, name: 'compare_rate', summary: '两期比率', wide: false, table: true,
      data: {
        columns: ['period', 'sample', 'hit', 'a'], rows: [['2018-06', 10, 5, 'x'], ['2018-07', 10, 6, 'x']],
        sql: 'SELECT 1', note: 'extra',
      },
    }],
  },
}

describe('TurnCard', () => {
  it('渲染问题、报告标题与证据表', () => {
    const node = mount(completedTurn)
    expect(node.querySelector('.question').textContent).toContain('多件订单占比')
    expect(node.querySelector('h3').textContent).toBe('分析报告')
    expect(node.querySelector('.activity summary span').textContent).toBe('分析过程')
    expect(node.querySelector('.plan strong').textContent).toContain('第 2 版')
    expect(node.querySelector('.plan li[data-state="completed"]').textContent).toContain('总体转化率')
    const evidence = node.querySelector('details[data-evidence="1"]')
    expect(evidence.querySelector('table').textContent).toContain('2018-07')
    expect(evidence.querySelector('details pre').textContent).toBe('SELECT 1')
  })

  it('test_dimension 证据展示 5 列', () => {
    const turn = structuredClone(completedTurn)
    turn.report.evidence = [{
      id: 1, name: 'test_dimension', summary: '追加', wide: true, table: true,
      data: { columns: ['a', 'b', 'c', 'd', 'e'], rows: [[1, 2, 3, 4, 5]] },
    }]
    const node = mount(turn)
    expect(node.querySelectorAll('details[data-evidence="1"] table th').length).toBe(5)
  })

  it('非成功轮次显示状态标题与默认文案', () => {
    const turn = structuredClone(completedTurn)
    turn.terminal = true
    turn.report = {
      title: '已取消', completed: false, answer: '分析已停止，已执行的步骤可以展开查看。',
      sections: null, evidence: [],
    }
    const node = mount(turn)
    expect(node.querySelector('h3').textContent).toBe('已取消')
    expect(node.querySelector('.answer').textContent).toContain('分析已停止')
    expect(node.querySelector('.copy')).toBeNull()
  })

  it('点击引用展开过程并定位证据', async () => {
    const node = mount(completedTurn)
    const activity = node.querySelector('details.activity')
    expect(activity.open).toBe(false)
    node.querySelector('.citation').click()
    await nextTick()
    await nextTick()
    expect(activity.open).toBe(true)
    expect(node.querySelector('details[data-evidence="1"]').open).toBe(true)
  })

  it('运行中显示摘要', () => {
    const turn = { ...completedTurn, terminal: false, meta: '2 次工具调用 · 3.0 s', summary: '核对两期比率', report: null, plan: null, logs: [] }
    const node = mount(turn)
    expect(node.querySelector('.activity summary span').textContent).toBe('核对两期比率')
    expect(node.querySelector('.activity summary small').textContent).toBe('2 次工具调用 · 3.0 s')
    expect(node.querySelector('.report')).toBeNull()
  })

  it('流式生成时显示模型增量与通道标签', () => {
    const turn = {
      ...completedTurn, terminal: false, report: null, plan: null, logs: [],
      stream: { channel: 'reasoning', text: '先核对两期口径' },
    }
    const node = mount(turn)
    const block = node.querySelector('.stream')
    expect(block.dataset.channel).toBe('reasoning')
    expect(block.querySelector('small').textContent).toBe('模型思考')
    expect(block.querySelector('p').textContent).toBe('先核对两期口径')
    const toolNode = mount({ ...turn, stream: { channel: 'tool', text: '{"month":"2026-07"}' } })
    expect(toolNode.querySelector('.stream small').textContent).toBe('工具参数')
  })

  it('没有增量或已结束时不留流式块', () => {
    const quiet = mount({ ...completedTurn, terminal: false, report: null, plan: null, logs: [], stream: { channel: '', text: '' } })
    expect(quiet.querySelector('.stream')).toBeNull()
    expect(mount(completedTurn).querySelector('.stream')).toBeNull()
  })
})
