<script setup>
import { labels } from '../lib/labels.js'

defineProps({
  samples: { type: Map, required: true },
  recent: { type: Array, required: true },
  selected: { type: String, default: '' },
  tableName: { type: Function, required: true },
  historyOpen: { type: Boolean, default: true },
})
const emit = defineEmits(['new', 'update:historyOpen'])
</script>

<template>
  <aside>
    <a class="brand" href="#">
      <svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="#5548e8"/><path d="M8 22v-6m7 6V9m7 13V12" stroke="white" stroke-width="3.4" stroke-linecap="round"/></svg>
      InsightAgent
    </a>
    <a href="#" id="new" class="button secondary" @click.prevent="emit('new')">
      <svg><use href="#plus"/></svg>新建会话
    </a>
    <details id="history-panel" :open="historyOpen" @toggle="emit('update:historyOpen', $event.target.open)">
      <summary><svg><use href="#history"/></svg>最近会话</summary>
      <nav id="recent" aria-label="最近会话">
        <a
          v-for="run in recent"
          :key="run.run_id"
          :href="'#' + run.run_id"
          :title="run.question"
          :aria-current="run.run_id === selected ? 'page' : null"
        >
          <span>{{ run.question }}</span>
          <small>{{ tableName(samples.get(run.dataset)) }} · {{ run.rounds }} 轮{{ run.status === 'completed' ? '' : ' · ' + labels[run.status] }}</small>
        </a>
        <p v-if="!recent.length">会话记录会保存在这里</p>
      </nav>
    </details>
  </aside>
</template>
