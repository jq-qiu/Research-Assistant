import { describe, expect, it } from 'vitest'
import { describe as describeEvent } from './describe.js'

describe('describe 事件文案', () => {
  it('工具成功带工具名与摘要', () => {
    expect(describeEvent('tool.succeeded', { name: 'compare_rate', summary: '两期' }))
      .toBe('核对两期比率 · 两期')
    expect(describeEvent('tool.failed', { name: 'test_dimension', summary: '缺字段' }))
      .toBe('追加检验维度未完成 · 缺字段')
    expect(describeEvent('tool.started', { name: 'unknown_tool' })).toBe('工具')
  })

  it('计划修订按 code 给中文说明', () => {
    expect(describeEvent('plan.revised', { code: 'test_dimension' })).toBe('证据不足，追加检验另一个候选维度')
    expect(describeEvent('plan.revised', { code: 'reversal' })).toBe('发现趋势反转，增加贡献分解')
    expect(describeEvent('plan.revised', { code: 'whatever' })).toBe('更新计划，补查遗漏指标')
  })

  it('核验通过区分未独立核验项', () => {
    expect(describeEvent('verification.passed', { code: 'ok', checks: [] })).toBe('报告核验通过')
    expect(describeEvent('verification.passed', { code: 'ok', checks: [{ level: 'not_available' }] }))
      .toBe('报告核验通过（1 项未独立核验）')
    expect(describeEvent('verification.passed', { code: 'exploratory' })).toBe('含未经独立复算的探索结果')
  })

  it('终态与未知事件', () => {
    expect(describeEvent('run.cancelled', {})).toBe('已取消')
    expect(describeEvent('run.completed', {})).toBe('已完成')
    expect(describeEvent('session.loaded', { history_pairs: 0 })).toBe('')
    expect(describeEvent('some.unknown', {})).toBe('')
  })
})
