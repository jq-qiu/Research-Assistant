import { labels } from './labels.js'

const hints = {
  interrupted: '服务中断，可从最近的检查点恢复。',
  cancelled: '分析已停止，已执行的步骤可以展开查看。',
  failed: '未能完成分析，请检查模型服务或重新发起任务。',
}

// 报告结构完全由后端返回的事件决定：所有文案都来自接口，不在前端拼结论。
export function buildReport(status, data, copyLabel) {
  const completed = status === 'completed'
  const answer = (data.answer || hints[status] || '') +
    (data.reason === 'model_error' ? ' 请检查模型服务和登录状态，恢复后可从检查点继续。' : '')
  const sample = data.evidence?.findLast(fact => fact.name === 'compare_rate')?.data
  const blocked = completed && sample?.window_check?.blocked
  const title = completed ? (blocked ? '分析报告 · 窗口待核实' : '分析报告') : labels[status]
  const scope = sample ? [
    sample.population.definition,
    '命中条件 · ' + sample.hit_definition,
    '基准月 ' + sample.comparison.baseline + ' · 调查月 ' + sample.comparison.target,
  ].join('\n') : ''
  const evidence = (data.evidence || []).map(fact => ({
    ...fact,
    wide: ['test_factor', 'test_dimension'].includes(fact.name),
    table: ['compare_rate', 'test_factor', 'probe_driver', 'test_dimension'].includes(fact.name),
  }))
  let sections = null
  if (sample && completed) {
    const lines = answer.split('\n')
    const limit = lines.find(line => line.startsWith('贡献按先改变')) || '结果描述两期差异，不能据此证明因果。'
    const premise = lines.find(line => line.startsWith('未出现预期的')) || ''
    const windowNote = sample.window_check?.blocked ? sample.window_check.lines.at(-1) : ''
    sections = [
      { title: '结论', text: [lines[0], premise, windowNote].filter(Boolean).join('\n') },
      { title: '统计口径', text: scope },
      { title: '关键证据', text: lines.slice(1).filter(line => line !== limit && line !== premise && line !== windowNote).join('\n').trim() },
      { title: '分析限制', text: limit },
    ]
  }
  return { status, completed, title, answer, scope, sample, evidence, sections, copyLabel }
}

// 把「……见 [2]。」拆成普通文本与可点击引用。引用只指向本轮证据，避免不同轮次同号串在一起。
export function splitCitations(text) {
  const parts = String(text ?? '').split(/(\[\d+\])/)
  return parts.map(part => {
    const match = /^\[(\d+)\]$/.exec(part)
    return match ? { cite: true, id: match[1], text: part } : { cite: false, text: part }
  }).filter(part => part.text)
}
