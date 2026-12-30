<script setup>
import { reactive, ref, onMounted, onBeforeUnmount, nextTick } from 'vue'
import Sidebar from './components/Sidebar.vue'
import HomeSection from './components/HomeSection.vue'
import TurnCard from './components/TurnCard.vue'
import { api, seconds, tableName } from './lib/api.js'
import { describe } from './lib/describe.js'
import { buildReport } from './lib/report.js'
import { labels } from './lib/labels.js'

const samples = reactive(new Map())
const recent = ref([])
const turns = ref([])
const current = ref(null)
const cursor = reactive({ seq: 0, turn: null })
const errorMsg = ref('')
const homeVisible = ref(true)
const detailVisible = ref(false)
const connectionLost = ref(false)
const workspace = ref('数据分析工作台')
const infoText = ref('本地工作区')
const messageText = ref('')
const statusText = ref('')
const composerVisible = ref(false)
const readonlyVisible = ref(false)
const readonlyText = ref('')
const cancelVisible = ref(false)
const retryVisible = ref(false)
const writable = ref(false)
const sendLabel = ref('发送追问')
const messagePlaceholder = ref('')
const historyOpen = ref(true)
const selectedId = ref('')
const timelineEl = ref(null)
const headerEl = ref(null)
const drafts = new Map()
const busy = ref(false)

const home = reactive({
  dataset: '', question: '', intro: '', file: '', dimensions: '',
  examples: [], exampleValue: '', preview: null, previewKind: 'table',
  startDisabled: false, removeVisible: false, questionReadOnly: false,
})

let stream = null
let historyTimer = null
let historyVersion = 0
let pageVersion = 0
let markReady
const ready = new Promise(resolve => { markReady = resolve })
let shownDefault = ''

const selected = () => location.hash.slice(1)

function setError(message = '') { errorMsg.value = message }

function refreshHistory() { historyList().catch(() => setError('无法更新最近会话')) }

async function historyList() {
  const version = ++historyVersion
  clearTimeout(historyTimer)
  const runs = await api('sessions')
  if (version !== historyVersion) return
  if (runs.some(run => run.status === 'running' && run.latest_id !== current.value?.run_id)) {
    historyTimer = setTimeout(refreshHistory, 4000)
  }
  recent.value = runs
}

function newTurn(question) {
  return reactive({
    run_id: null, question, summary: '正在分析', meta: '', calls: 0,
    terminal: false, status: '', plan: null, logs: [], report: null, reason: null,
    stream: { channel: '', text: '' },
  })
}

function render(event) {
  const { seq, kind, data, elapsed_ms: elapsed } = event
  if (seq <= cursor.seq) return
  cursor.seq = seq
  if (kind === 'run.resuming') {
    if (data.supplement) {
      const fresh = newTurn(data.supplement)
      turns.value.push(fresh)
      cursor.turn = fresh
    }
    cursor.turn.reason = null
  }
  const turn = cursor.turn
  if (!turn) return
  if (kind === 'turn.started') {
    turn.stream = { channel: '', text: '' }
  } else if (kind === 'model.delta') {
    // 增量只保留最近一段，避免长回答把页面撑爆；最终消息仍以 model.succeeded 为准。
    if (turn.stream.channel && turn.stream.channel !== data.channel) turn.stream.text = ''
    turn.stream.channel = data.channel
    turn.stream.text = (turn.stream.text + (data.text || '')).slice(-1200)
  } else if (kind === 'model.succeeded' || kind === 'model.failed' || kind === 'model.cancelled') {
    turn.stream = { channel: '', text: '' }
  }
  if (data.steps) turn.plan = { revision: data.revision, steps: data.steps }
  const text = describe(kind, data)
  if (text) turn.summary = text
  if (text && !['turn.started', 'tool.started', 'run.completed'].includes(kind)) {
    turn.logs.push({ time: seconds(elapsed), text })
  }
  if (kind === 'tool.started') turn.calls++
  const terminal = kind.startsWith('run.') && labels[kind.slice(4)]
  if (terminal) {
    turn.reason = data.reason
    if (current.value) current.value.reason = data.reason
    turn.terminal = true
    turn.status = kind.slice(4)
    turn.report = buildReport(kind.slice(4), data)
    turn.summary = ''
  }
  const usage = data.usage?.total_tokens
  const cost = data.usage?.cost
  turn.meta = [
    turn.calls ? turn.calls + ' 次工具调用' : '', seconds(elapsed),
    usage != null ? usage.toLocaleString() + ' tokens' : '',
    cost != null ? '¥' + Number(cost).toFixed(4) : '',
  ].filter(Boolean).join(' · ')
}

function appendRun(run) {
  const turn = newTurn(run.question)
  turn.run_id = run.run_id
  turns.value.push(turn)
  cursor.seq = 0
  cursor.turn = turn
  for (const event of run.events || []) render(event)
}

function showComposer() {
  const run = current.value
  if (!run) return
  const { status, session_id, dataset, reason } = run
  workspace.value = tableName(samples.get(dataset))
  infoText.value = dataset === 'demo' ? '离线演示 · 预设步骤' : '本地工作区'
  const running = status === 'running'
  const needsInput = status === 'needs_input'
  const retry = status === 'interrupted' || (status === 'failed' && reason === 'model_error')
  const available = samples.has(dataset)
  const canWrite = available && (needsInput || (Boolean(session_id) && !running && !needsInput))
  composerVisible.value = running || canWrite || (available && retry)
  readonlyVisible.value = !composerVisible.value
  readonlyText.value = !available ? '原表已移除，仅可回放。'
    : dataset === 'demo' ? '离线演示使用预设问题。新建会话并选择在线数据表即可连续追问。'
    : '本轮已结束，请新建会话重新分析。'
  cancelVisible.value = running
  retryVisible.value = retry && !running
  writable.value = canWrite
  messagePlaceholder.value = needsInput ? '补充统计口径或筛选条件…'
    : status === 'completed' ? '继续追问这份数据…' : '在当前会话提出新问题…'
  sendLabel.value = needsInput ? '发送补充说明' : '发送追问'
  statusText.value = running ? '正在分析…' : retry ? '可恢复本轮或发送新问题' : needsInput ? '等待补充说明'
    : (status === 'completed' ? tableName(samples.get(dataset)) : '本轮未写入分析记忆') + ' · Enter 发送'
}

async function toLatest() {
  await nextTick()
  const last = timelineEl.value?.lastElementChild
  if (!last) return
  const top = last.getBoundingClientRect().top + scrollY
  const header = headerEl.value?.offsetHeight ?? 0
  window.scrollTo({ top: Math.max(0, top - header - 20), behavior: 'instant' })
}

function closeStream() {
  stream?.close()
  stream = null
}

function listen() {
  closeStream()
  const runId = current.value.run_id
  const source = new EventSource('/api/runs/' + runId + '/events?after=' + cursor.seq)
  stream = source
  source.onmessage = event => {
    if (stream !== source) return
    const nearEnd = document.documentElement.scrollHeight - innerHeight - scrollY < 100
    render(JSON.parse(event.data))
    if (nearEnd) toLatest()
  }
  source.onopen = () => { if (stream === source) connectionLost.value = false }
  source.onerror = () => {
    if (stream !== source) return
    if (source.readyState === EventSource.CLOSED) setError('无法读取进度，请刷新页面重试。')
    else connectionLost.value = true
  }
  source.addEventListener('end', event => {
    source.close()
    if (stream !== source) return
    stream = null
    connectionLost.value = false
    const nearEnd = document.documentElement.scrollHeight - innerHeight - scrollY < 100
    Object.assign(current.value, JSON.parse(event.data))
    showComposer()
    if (nearEnd) toLatest()
    refreshHistory()
  })
}

async function preview() {
  const id = home.dataset
  let table = samples.get(id)
  home.startDisabled = true
  home.removeVisible = false
  home.preview = null
  home.file = '正在读取…'
  home.dimensions = ''
  if (!table) return
  // 用户在初始化完成前已经输入时，不能被默认问题覆盖。
  const untouched = !home.question || home.question === shownDefault
  home.question = untouched ? (drafts.get(id) ?? table.question) : home.question
  shownDefault = table.question
  if (home.question !== table.question) drafts.set(id, home.question)
  home.questionReadOnly = id === 'demo'
  home.examples = []
  home.exampleValue = ''
  if (table.tables) return previewOlist(table)
  if (!table.rows) {
    try {
      table = await api('datasets/' + id)
    } catch (e) {
      if (id === home.dataset) { home.file = '无法读取'; setError(e.message) }
      return
    }
    if (id !== home.dataset) return
  }
  home.startDisabled = false
  home.removeVisible = Boolean(table.uploaded)
  home.file = table.file
  home.intro = table.id === 'demo'
    ? '离线演示使用固定问题和预设步骤，实际计算并核对数据，不调用模型。'
    : '选择样例或上传 UTF-8 编码的 CSV，单个文件不超过 1 MiB。'
  home.dimensions = table.count + ' 行 · ' + table.columns.length + ' 列' +
    (table.count > table.rows.length ? '，预览前 ' + table.rows.length + ' 行' : '')
  home.previewKind = 'table'
  home.preview = {
    columns: table.columns.map((value, i) => {
      const stats = table.profile[table.columns[i]]
      return {
        value, numeric: stats.kind === 'number',
        badge: (stats.kind === 'number' ? '数值' : '文本') + ' · 空值 ' + stats.empty,
        missing: Boolean(stats.empty),
      }
    }),
    rows: table.rows.map(fields => fields.map((value, i) => ({
      value: value || '—', numeric: table.profile[table.columns[i]].kind === 'number',
    }))),
  }
}

function previewOlist(table) {
  home.startDisabled = false
  home.intro = table.intro || '试问销售额为什么下降，系统会先核对降幅，再决定查哪些分组。也可以选择其他业务问题。分析会调用模型。'
  home.file = table.file
  home.dimensions = table.tables.orders.rows.toLocaleString() + ' 笔订单 · 7 张原表 · 1 张汇总表'
  home.examples = table.questions.map(([title, question], i) => ({ index: i + 1, title, value: question }))
  const draft = drafts.get(table.id)
  const picked = draft === undefined ? table.question : home.question
  home.exampleValue = table.questions.some(([, q]) => q === picked) ? picked : ''
  home.previewKind = 'dictionary'
  home.preview = {
    columns: ['表名', '行数', '统计粒度与关联', '字段'],
    rows: Object.entries(table.tables).map(([name, info]) => [
      name, info.rows.toLocaleString(), info.grain, info.columns.join(', '),
    ]),
  }
}

async function upload(file) {
  if (!file) return
  if (!/\.csv$/i.test(file.name) || file.size > 1024 * 1024) return setError('请选择不超过 1 MiB 的 CSV 文件。')
  setError()
  try {
    const table = await api('datasets', {
      method: 'POST', body: file,
      headers: { 'Content-Type': 'text/csv', 'X-File-Name': encodeURIComponent(file.name) },
    })
    samples.set(table.id, table)
    home.dataset = table.id
    await preview()
  } catch (e) {
    setError(e.message)
  }
}

async function removeTable() {
  const id = home.dataset
  const table = samples.get(id)
  if (!table.uploaded || !confirm('移除 ' + tableName(table) + ' 的本地原表？历史问答、报告和检查点仍会保留，相关任务将无法继续或追问。')) return
  try {
    await api('datasets/' + id, { method: 'DELETE' })
    samples.delete(id)
    drafts.delete(id)
    home.dataset = [...samples.keys()][0] || ''
    await preview()
    await historyList()
  } catch (e) {
    setError(e.message)
  }
}

function newSession() {
  if (selected()) history.replaceState(null, '', '#')
  openPage()
}

function onDataset(value) {
  setError()
  home.dataset = value
  home.question = ''
  shownDefault = ''
  preview()
}

function onQuestionInput(value) {
  home.question = value
  drafts.set(home.dataset, value)
  if (samples.get(home.dataset)?.tables) home.exampleValue = ''
}

function onExampleChange(value) {
  home.question = value
  home.exampleValue = value
  drafts.set(home.dataset, value)
}

async function submit(path, body) {
  if (busy.value) return
  busy.value = true
  const version = pageVersion
  setError()
  try {
    const run = await api(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
    if (version !== pageVersion) return
    if (path === 'runs') {
      drafts.delete(run.dataset)
      preview()
      location.hash = run.run_id
      return
    }
    if (path.endsWith('/cancel')) {
      Object.assign(current.value, run)
      showComposer()
      return
    }
    messageText.value = ''
    if (path.endsWith('/followup')) {
      current.value = run
      const turn = newTurn(run.question)
      turn.run_id = run.run_id
      turns.value.push(turn)
      cursor.seq = 0
      cursor.turn = turn
    } else {
      Object.assign(current.value, run)
    }
    showComposer()
    listen()
    refreshHistory()
    toLatest()
  } catch (e) {
    if (version === pageVersion) setError(e.message)
  } finally {
    busy.value = false
  }
}

async function submitAsk() {
  await ready
  const question = home.question.trim()
  if (!question) return
  submit('runs', { dataset: home.dataset, question })
}

function submitComposer() {
  const text = messageText.value.trim()
  if (!text || !writable.value || !current.value) return
  if (current.value.status === 'needs_input') {
    submit('runs/' + current.value.run_id + '/resume', { supplement: text })
  } else {
    submit('runs/' + current.value.run_id + '/followup', { question: text })
  }
}

function cancelRun() { if (current.value) submit('runs/' + current.value.run_id + '/cancel', {}) }
function retryRun() { if (current.value) submit('runs/' + current.value.run_id + '/resume', { supplement: '' }) }

function copyReport(report) {
  const text = report.scope ? report.answer + '\n\n统计口径\n' + report.scope : report.answer
  navigator.clipboard?.writeText(text).catch(() => setError('无法访问剪贴板，请选中报告文字复制。'))
}

async function openPage() {
  const version = ++pageVersion
  closeStream()
  current.value = null
  cursor.seq = 0
  cursor.turn = null
  setError()
  const id = selected()
  selectedId.value = id
  homeVisible.value = !id
  detailVisible.value = false
  connectionLost.value = false
  turns.value = []
  workspace.value = id ? '会话' : '数据分析工作台'
  infoText.value = '本地工作区'
  messageText.value = ''
  if (window.matchMedia('(max-width: 820px)').matches) historyOpen.value = false
  if (!id) {
    await preview()
    refreshHistory()
    return
  }
  if (!/^[a-f0-9]{32}$/.test(id)) return setError('任务编号无效')
  try {
    const runs = await api('runs/' + id + '/conversation')
    if (version !== pageVersion) return
    if (id !== runs[0].run_id) {
      history.replaceState(null, '', '#' + runs[0].run_id)
      selectedId.value = runs[0].run_id
    }
    for (const run of runs) {
      current.value = run
      appendRun(run)
    }
    showComposer()
    detailVisible.value = true
    await toLatest()
    if (current.value.status === 'running') listen()
  } catch (e) {
    if (version === pageVersion) setError(e.message)
  } finally {
    if (version === pageVersion) refreshHistory()
  }
}

function onKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    submitComposer()
  }
}

function autoGrow(event) {
  const el = event.target
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 160) + 'px'
}

onMounted(async () => {
  try {
    for (const table of await api('datasets')) samples.set(table.id, table)
    home.dataset = [...samples.keys()][0] || ''
    await preview()
    markReady()
    window.addEventListener('hashchange', openPage)
    window.matchMedia('(max-width: 820px)').addEventListener('change', e => { historyOpen.value = !e.matches })
    await openPage()
  } catch (e) {
    console.error('工作台初始化失败', e)
    setError('工作台加载失败，请刷新页面重试。')
    markReady()
  }
})

onBeforeUnmount(() => {
  closeStream()
  window.removeEventListener('hashchange', openPage)
})
</script>

<template>
  <svg class="symbols" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
    <symbol id="grid" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M3 15h18M10 10v10"/></symbol>
    <symbol id="plus" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></symbol>
    <symbol id="up" viewBox="0 0 24 24"><path d="M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5"/></symbol>
    <symbol id="arrow" viewBox="0 0 24 24"><path d="M4 12h16m-7-7 7 7-7 7"/></symbol>
    <symbol id="chevron" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></symbol>
    <symbol id="pulse" viewBox="0 0 24 24"><path d="M2 12h5l3-8 4 16 3-8h5"/></symbol>
    <symbol id="copy" viewBox="0 0 24 24"><rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 5V3H4v13h1"/></symbol>
    <symbol id="send-icon" viewBox="0 0 24 24"><path d="M12 20V4M5 11l7-7 7 7"/></symbol>
    <symbol id="history" viewBox="0 0 24 24"><path d="M3 12a9 9 0 1 0 2-6L3 8m0-5v5h5m4-1v5l3 2"/></symbol>
  </svg>
  <Sidebar :samples="samples" :recent="recent" :selected="selectedId" :table-name="tableName"
           :history-open="historyOpen" @update:history-open="historyOpen = $event" @new="newSession" />
  <main>
    <header ref="headerEl"><span id="workspace">{{ workspace }}</span><small id="info"><i></i>{{ infoText }}</small></header>
    <div class="content">
      <p id="error" role="alert" :hidden="!errorMsg">{{ errorMsg }}</p>
      <HomeSection
        :hidden="!homeVisible"
        :dataset="home.dataset" :samples="samples" :question="home.question" :intro="home.intro"
        :file="home.file" :dimensions="home.dimensions" :examples="home.examples"
        :example-value="home.exampleValue" :preview="home.preview" :preview-kind="home.previewKind"
        :start-disabled="home.startDisabled || busy" :remove-visible="home.removeVisible"
        :question-read-only="home.questionReadOnly"
        @update:dataset="onDataset" @update:question="onQuestionInput" @example="onExampleChange"
        @upload="upload" @remove="removeTable" @submit="submitAsk"
      />
      <section id="detail" :hidden="!detailVisible" aria-label="会话">
        <div id="timeline" ref="timelineEl">
          <TurnCard v-for="(turn, i) in turns" :key="i" :turn="turn" @copy="copyReport" />
        </div>
        <p id="connection" role="status" :hidden="!connectionLost">进度连接已断开，正在重新连接…</p>
        <div id="dock">
          <form id="composer" :hidden="!composerVisible" @submit.prevent="submitComposer">
            <textarea id="message" v-model="messageText" aria-label="会话消息" rows="1" maxlength="2000" required
                      :hidden="!writable" :disabled="!writable" :placeholder="messagePlaceholder"
                      @input="autoGrow" @keydown="onKeydown"></textarea>
            <div class="row">
              <small id="status" role="status">{{ statusText }}</small>
              <button type="button" id="cancel" class="secondary" :hidden="!cancelVisible" :disabled="busy" @click="cancelRun">停止分析</button>
              <button type="button" id="retry" class="secondary" :hidden="!retryVisible" :disabled="busy" @click="retryRun">恢复分析</button>
              <button type="submit" id="send" :aria-label="sendLabel" :hidden="!writable" :disabled="busy"><svg><use href="#send-icon"/></svg></button>
            </div>
          </form>
          <p id="readonly" :hidden="!readonlyVisible">{{ readonlyText }}</p>
        </div>
      </section>
    </div>
  </main>
</template>
