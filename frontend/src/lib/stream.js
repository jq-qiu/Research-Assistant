import { seconds } from './api.js'

// 事件流游标：重连或回放时可能收到已渲染过的事件，seq 不大于游标的一律跳过。
export function advanceCursor(cursor, seq) {
  if (seq <= cursor.seq) return false
  cursor.seq = seq
  return true
}

// model.delta 只保留最近一段；切换通道（如从正文换到思考）时清空上一段。
export function mergeDelta(stream, data, limit = 1200) {
  const channel = data.channel || ''
  const base = stream.channel && stream.channel !== channel ? '' : stream.text
  return { channel, text: (base + (data.text || '')).slice(-limit) }
}

// 回合右上角的元信息：调用次数、耗时、token 与费用，缺项省略。
export function turnMeta({ calls = 0, elapsed = 0, usage = null } = {}) {
  const cost = usage?.cost
  const tokens = usage?.total_tokens
  return [
    calls ? calls + ' 次工具调用' : '', seconds(elapsed),
    tokens != null ? tokens.toLocaleString() + ' tokens' : '',
    cost != null ? '¥' + Number(cost).toFixed(4) : '',
  ].filter(Boolean).join(' · ')
}

// 输入区权限与提示文案：只有可写时才显示输入框，等待补充、可恢复与已结束分别提示。
export function composerState(run, { available = false, demo = false, tableLabel = '' } = {}) {
  const running = run.status === 'running'
  const needsInput = run.status === 'needs_input'
  const retry = run.status === 'interrupted' || (run.status === 'failed' && run.reason === 'model_error')
  const writable = available && (needsInput || (Boolean(run.session_id) && !running && !needsInput))
  const composerVisible = running || writable || (available && retry)
  return {
    composerVisible,
    readonlyVisible: !composerVisible,
    readonlyText: !available ? '原表已移除，仅可回放。'
      : demo ? '离线演示使用预设问题。新建会话并选择在线数据表即可连续追问。'
      : '本轮已结束，请新建会话重新分析。',
    cancelVisible: running,
    retryVisible: retry && !running,
    writable,
    messagePlaceholder: needsInput ? '补充统计口径或筛选条件…'
      : run.status === 'completed' ? '继续追问这份数据…' : '在当前会话提出新问题…',
    sendLabel: needsInput ? '发送补充说明' : '发送追问',
    statusText: running ? '正在分析…' : retry ? '可恢复本轮或发送新问题' : needsInput ? '等待补充说明'
      : (run.status === 'completed' ? tableLabel : '本轮未写入分析记忆') + ' · Enter 发送',
  }
}
