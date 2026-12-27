<script setup>
import { computed, ref } from 'vue'
import { tableName } from '../lib/api.js'

const props = defineProps({
  dataset: { type: String, default: '' },
  samples: { type: Map, required: true },
  question: { type: String, default: '' },
  intro: { type: String, default: '' },
  file: { type: String, default: '' },
  dimensions: { type: String, default: '' },
  examples: { type: Array, default: () => [] },
  exampleValue: { type: String, default: '' },
  preview: { type: Object, default: () => null },
  previewKind: { type: String, default: 'table' },
  startDisabled: { type: Boolean, default: false },
  removeVisible: { type: Boolean, default: false },
  questionReadOnly: { type: Boolean, default: false },
})
const emit = defineEmits(['update:dataset', 'update:question', 'example', 'upload', 'remove', 'submit'])
const fileInput = ref(null)

const builtin = computed(() => [...props.samples.values()].filter(t => !t.uploaded))
const uploaded = computed(() => [...props.samples.values()].filter(t => t.uploaded))

function onFile(event) {
  const file = event.target.files[0]
  event.target.value = ''
  emit('upload', file)
}
</script>

<template>
  <section id="home">
    <h1>想从数据中了解什么？</h1>
    <p class="intro">{{ intro }}</p>
    <label id="example-picker" v-show="examples.length">业务问题
      <select aria-label="选择 Olist 业务问题" :value="exampleValue" @change="emit('example', $event.target.value)">
        <option value="">自定义问题</option>
        <option v-for="item in examples" :key="item.index" :value="item.value">{{ item.index }}. {{ item.title }}</option>
      </select>
    </label>
    <form id="ask" class="panel" @submit.prevent="emit('submit')">
      <textarea
        aria-label="分析问题"
        placeholder="输入你想分析的问题"
        rows="3"
        maxlength="2000"
        required
        :value="question"
        :readonly="questionReadOnly"
        @input="emit('update:question', $event.target.value)"
      ></textarea>
      <div class="row controls">
        <label class="picker">
          <svg><use href="#grid"/></svg>
          <select aria-label="数据表" :value="dataset" @change="emit('update:dataset', $event.target.value)">
            <optgroup v-if="builtin.length" label="内置样例">
              <option v-for="table in builtin" :key="table.id" :value="table.id">{{ tableName(table) }}</option>
            </optgroup>
            <optgroup v-if="uploaded.length" label="我的数据表">
              <option v-for="table in uploaded" :key="table.id" :value="table.id">{{ tableName(table) }}</option>
            </optgroup>
          </select>
          <svg><use href="#chevron"/></svg>
        </label>
        <input type="file" accept=".csv,text/csv" hidden ref="fileInput" @change="onFile">
        <button type="button" class="secondary" @click="fileInput.click()"><svg><use href="#up"/></svg>上传 CSV</button>
        <button type="submit" id="start" :disabled="startDisabled">开始分析<svg><use href="#arrow"/></svg></button>
      </div>
    </form>
    <small id="privacy">上传只在本机保存。开始分析后，问题、字段信息和计算结果会发给配置的模型服务。</small>
    <div class="row preview">
      <h2><svg><use href="#grid"/></svg><span>{{ file }}</span></h2>
      <small>{{ dimensions }}</small>
      <button type="button" v-show="removeVisible" @click="emit('remove')">移除原表</button>
    </div>
    <div class="panel scroll">
      <table v-if="preview" id="preview" :class="{ dictionary: previewKind === 'dictionary' }" aria-label="数据预览和列统计">
        <template v-if="previewKind === 'dictionary'">
          <thead>
            <tr><th v-for="(cell, i) in preview.columns" :key="i">{{ cell }}</th></tr>
          </thead>
          <tbody>
            <tr v-for="(row, r) in preview.rows" :key="r">
              <td v-for="(cell, c) in row" :key="c">{{ cell }}</td>
            </tr>
          </tbody>
        </template>
        <template v-else>
          <thead>
            <tr>
              <th>#</th>
              <th v-for="(cell, i) in preview.columns" :key="i">
                {{ cell.value }}
                <small :class="{ missing: cell.missing }">{{ cell.badge }}</small>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, r) in preview.rows" :key="r">
              <td>{{ r + 1 }}</td>
              <td v-for="(cell, c) in row" :key="c" :class="{ num: cell.numeric }">{{ cell.value }}</td>
            </tr>
          </tbody>
        </template>
      </table>
    </div>
  </section>
</template>
