<script setup>
import { computed, nextTick, ref } from 'vue'
import { steps } from '../lib/labels.js'
import { splitCitations } from '../lib/report.js'
import SalesComparison from './SalesComparison.vue'

const props = defineProps({ turn: { type: Object, required: true } })
const emit = defineEmits(['copy'])
const activityOpen = ref(false)
const factsRoot = ref(null)
const copied = ref(false)
let copiedTimer = null

const mark = { completed: '✓', ready: '◉', blocked: '○' }
const streamLabels = { reasoning: '模型思考', content: '模型输出', tool: '工具参数' }
const streamLabel = computed(() => streamLabels[props.turn.stream?.channel] || '模型输出')

async function cite(id) {
  activityOpen.value = true
  await nextTick()
  const item = factsRoot.value?.querySelector(`details[data-evidence="${id}"]`)
  if (!item) return
  item.open = true
  item.querySelector('summary')?.focus({ preventScroll: true })
  item.scrollIntoView({ block: 'center' })
}

function copy() {
  emit('copy', props.turn.report)
  copied.value = true
  clearTimeout(copiedTimer)
  copiedTimer = setTimeout(() => { copied.value = false }, 1600)
}

function raw(fact) {
  return JSON.stringify(Object.fromEntries(Object.entries(fact.data).filter(([key]) => key !== 'sql')), null, 2)
}
</script>

<template>
  <article class="turn">
    <h2 class="question">{{ turn.question }}</h2>
    <div class="stream" v-if="turn.stream && turn.stream.text" :data-channel="turn.stream.channel" aria-live="polite">
      <small>{{ streamLabel }}</small>
      <p>{{ turn.stream.text }}</p>
    </div>
    <details
      class="activity"
      :open="activityOpen"
      :class="{ running: turn.meta && !turn.terminal }"
      @toggle="activityOpen = $event.target.open"
    >
      <summary>
        <svg class="pulse"><use href="#pulse"/></svg>
        <span>{{ turn.terminal ? '分析过程' : (turn.summary || '正在分析') }}</span>
        <small>{{ turn.meta }}</small>
        <svg class="caret"><use href="#chevron"/></svg>
      </summary>
      <div class="process">
        <div class="plan" v-if="turn.plan">
          <strong>分析计划 · 第 {{ turn.plan.revision }} 版</strong>
          <ul>
            <li v-for="(step, i) in turn.plan.steps" :key="i" :data-state="step.status">
              {{ mark[step.status] }} {{ step.label || steps[step.id] || step.id }}
            </li>
          </ul>
        </div>
        <ol class="log">
          <li v-for="(line, i) in turn.logs" :key="i">
            <time>{{ line.time }}</time>
            <span>{{ line.text }}</span>
          </li>
        </ol>
        <div class="facts" ref="factsRoot">
          <details v-for="fact in turn.report?.evidence || []" :key="fact.id" :data-evidence="fact.id">
            <summary>证据 {{ fact.id }} · {{ fact.summary }}</summary>
            <div v-if="fact.table" class="scroll">
              <table :aria-label="'证据 ' + fact.id + ' 的计算结果'">
                <thead>
                  <tr>
                    <th v-for="(cell, i) in fact.data.columns.slice(0, fact.wide ? 5 : 4)" :key="i">{{ cell }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(row, r) in fact.data.rows" :key="r">
                    <td v-for="(cell, c) in row.slice(0, fact.wide ? 5 : 4)" :key="c">{{ cell }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <details v-if="fact.data.sql">
              <summary>查看 SQL</summary>
              <pre>{{ fact.data.sql }}</pre>
            </details>
            <details>
              <summary>查看原始结果</summary>
              <pre>{{ raw(fact) }}</pre>
            </details>
          </details>
        </div>
      </div>
    </details>
    <section class="report" v-if="turn.report">
      <div class="row">
        <h3>{{ turn.report.title }}</h3>
        <button v-if="turn.report.completed" type="button" class="copy" title="复制报告" @click="copy">
          <svg><use href="#copy"/></svg><span>{{ copied ? '已复制' : '复制' }}</span>
        </button>
      </div>
      <SalesComparison :report="turn.report" v-if="turn.report.completed" />
      <div class="answer" v-if="turn.report.sections">
        <template v-for="(section, si) in turn.report.sections" :key="si">
          <h4>{{ section.title }}</h4>
          <p>
            <template v-for="(part, pi) in splitCitations(section.text)" :key="pi">
              <button v-if="part.cite" type="button" class="citation" :title="part.text" @click="cite(part.id)">{{ part.text }}</button>
              <template v-else>{{ part.text }}</template>
            </template>
          </p>
        </template>
      </div>
      <div class="answer" v-else>
        <template v-for="(part, pi) in splitCitations(turn.report.answer)" :key="pi">
          <button v-if="part.cite" type="button" class="citation" :title="part.text" @click="cite(part.id)">{{ part.text }}</button>
          <template v-else>{{ part.text }}</template>
        </template>
      </div>
    </section>
  </article>
</template>
