import { describe, expect, it } from 'vitest'
import { advanceCursor, composerState, mergeDelta, turnMeta } from './stream.js'

describe('事件游标去重', () => {
  it('seq 不大于游标时丢弃，重连回放不会重复渲染', () => {
    const cursor = { seq: 5 }
    expect(advanceCursor(cursor, 5)).toBe(false)
    expect(advanceCursor(cursor, 3)).toBe(false)
    expect(cursor.seq).toBe(5)
    expect(advanceCursor(cursor, 6)).toBe(true)
    expect(cursor.seq).toBe(6)
  })
})

describe('model.delta 增量合并', () => {
  it('同通道追加并只保留尾部 1200 字', () => {
    let stream = { channel: '', text: '' }
    stream = mergeDelta(stream, { channel: 'content', text: '甲' })
    stream = mergeDelta(stream, { channel: 'content', text: '乙' })
    expect(stream).toEqual({ channel: 'content', text: '甲乙' })
    const long = mergeDelta(stream, { channel: 'content', text: 'x'.repeat(1300) })
    expect(long.text.length).toBe(1200)
    expect(long.text.endsWith('x'.repeat(10))).toBe(true)
  })

  it('切换通道时清空上一段', () => {
    const stream = mergeDelta({ channel: 'reasoning', text: '思考' }, { channel: 'content', text: '回答' })
    expect(stream).toEqual({ channel: 'content', text: '回答' })
  })

  it('缺失 text 不报错', () => {
    expect(mergeDelta({ channel: 'content', text: '甲' }, { channel: 'content' }))
      .toEqual({ channel: 'content', text: '甲' })
  })
})

describe('回合元信息', () => {
  it('按需拼接调用次数、耗时、token 与费用', () => {
    expect(turnMeta({ calls: 2, elapsed: 3500, usage: { total_tokens: 1200, cost: 0.01234 } }))
      .toBe('2 次工具调用 · 3.5 s · 1,200 tokens · ¥0.0123')
    expect(turnMeta({ elapsed: 200 })).toBe('0.2 s')
    expect(turnMeta()).toBe('0.0 s')
  })
})

describe('输入区状态', () => {
  it('运行中显示停止按钮，只读回放', () => {
    const state = composerState({ status: 'running', session_id: 's1', dataset: 'orders' },
      { available: true, tableLabel: '订单销售' })
    expect(state).toMatchObject({
      composerVisible: true, readonlyVisible: false, cancelVisible: true,
      retryVisible: false, writable: false, statusText: '正在分析…',
    })
  })

  it('等待补充时可写且提示补充说明', () => {
    const state = composerState({ status: 'needs_input', session_id: 's1' }, { available: true })
    expect(state).toMatchObject({
      writable: true, cancelVisible: false, sendLabel: '发送补充说明',
      messagePlaceholder: '补充统计口径或筛选条件…', statusText: '等待补充说明',
    })
  })

  it('已完成且有会话时只能继续追问', () => {
    const ready = composerState({ status: 'completed', session_id: 's1' },
      { available: true, tableLabel: '订单销售' })
    expect(ready).toMatchObject({
      writable: true, composerVisible: true, messagePlaceholder: '继续追问这份数据…',
      statusText: '订单销售 · Enter 发送', sendLabel: '发送追问',
    })
    const fresh = composerState({ status: 'completed' }, { available: true, tableLabel: '订单销售' })
    expect(fresh).toMatchObject({ writable: false, readonlyVisible: true })
  })

  it('模型失败或中断可恢复，原表移除后不可写', () => {
    const retry = composerState({ status: 'failed', reason: 'model_error' }, { available: true })
    expect(retry).toMatchObject({
      composerVisible: true, retryVisible: true, cancelVisible: false, writable: false,
      statusText: '可恢复本轮或发送新问题',
    })
    const interrupted = composerState({ status: 'interrupted' }, { available: true })
    expect(interrupted.retryVisible).toBe(true)
    const gone = composerState({ status: 'completed', session_id: 's1' }, { available: false })
    expect(gone).toMatchObject({
      composerVisible: false, readonlyVisible: true, writable: false, readonlyText: '原表已移除，仅可回放。',
    })
  })

  it('离线演示提示新建会话', () => {
    const demo = composerState({ status: 'completed' }, { available: true, demo: true, tableLabel: '离线演示' })
    expect(demo.readonlyVisible).toBe(true)
    expect(demo.readonlyText).toContain('离线演示使用预设问题')
    expect(demo.statusText).toBe('离线演示 · Enter 发送')
  })
})
