// 与后端 /api 交互的最小封装。错误优先取 detail 字符串。
export async function api(path, options = {}) {
  const response = await fetch('/api/' + path, { ...options, cache: 'no-store' })
  if (response.status === 204) return
  const result = await response.json()
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '请检查输入内容')
  return result
}

export function seconds(ms) {
  return (ms / 1000).toFixed(1) + ' s'
}

export function tableName(table) {
  if (!table) return '原表已移除'
  return table.uploaded ? table.file + ' · ' + table.id.slice(0, 6) : table.name
}
