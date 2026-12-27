import { describe, expect, it } from 'vitest'
import { buildReport, splitCitations } from './report.js'

const sample = {
  id: 1, name: 'compare_rate', summary: '两期比率',
  data: {
    population: { definition: '已签收且有明细的订单' }, hit_definition: '商品额超过 100 雷亚尔',
    comparison: { baseline: '2018-06', target: '2018-07' },
    window_check: { blocked: false }, rows: [],
  },
}

describe('buildReport', () => {
  it('把成功报告拆成四个固定小节', () => {
    const report = buildReport('completed', {
      answer: '变化 +1.000 个百分点。[1]\n同向贡献最大的组为 甲，贡献 +1.000。\n贡献按先改变样本构成、再改变组内比率计算。各维度不能相加，差异不能证明因果。',
      evidence: [sample],
    })
    expect(report.title).toBe('分析报告')
    expect(report.sections.map(s => s.title)).toEqual(['结论', '统计口径', '关键证据', '分析限制'])
    expect(report.sections[0].text).toContain('+1.000 个百分点')
    expect(report.sections[1].text).toContain('基准月 2018-06')
    expect(report.sections[3].text).toContain('差异不能证明因果')
  })

  it('窗口被阻断时标题标为待核实', () => {
    const report = buildReport('completed', {
      answer: '变化 +16.667。\n窗口说明。\n贡献按先改变样本构成、再改变组内比率计算。',
      evidence: [{ ...sample, data: { ...sample.data, window_check: { blocked: true, lines: ['窗口结论'] } } }],
    })
    expect(report.title).toBe('分析报告 · 窗口待核实')
    expect(report.sections[0].text).toContain('窗口结论')
  })

  it('非 completed 状态使用对应标题与缺省提示', () => {
    const report = buildReport('cancelled', { answer: '', reason: '' })
    expect(report.title).toBe('已取消')
    expect(report.answer).toContain('分析已停止')
    expect(report.completed).toBe(false)
  })

  it('证据按名称标记宽度与是否带表', () => {
    const report = buildReport('completed', {
      answer: 'x\n贡献按先改变', evidence: [
        { id: 1, name: 'compare_rate', summary: 's', data: {
            population: { definition: '订单' }, hit_definition: 'x',
            comparison: { baseline: '2018-06', target: '2018-07' } } },
        { id: 2, name: 'test_dimension', summary: 's', data: {} },
        { id: 3, name: 'execute_sql', summary: 's', data: {} },
      ],
    })
    expect(report.evidence.map(e => [e.name, e.wide, e.table])).toEqual([
      ['compare_rate', false, true],
      ['test_dimension', true, true],
      ['execute_sql', false, false],
    ])
  })
})

describe('splitCitations', () => {
  it('把 [n] 拆成可点引用', () => {
    expect(splitCitations('上升 [1]，再看 [12]。')).toEqual([
      { cite: false, text: '上升 ' },
      { cite: true, id: '1', text: '[1]' },
      { cite: false, text: '，再看 ' },
      { cite: true, id: '12', text: '[12]' },
      { cite: false, text: '。' },
    ])
  })

  it('空值返回空数组', () => {
    expect(splitCitations(undefined)).toEqual([])
  })
})
