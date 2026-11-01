<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({ report: { type: Object, required: true } })
const active = ref(0)

const metrics = [
  { title: '商品额', measure: row => row[3] / 100, unit: '雷亚尔', digits: 2 },
  { title: '订单量', measure: row => row[1], unit: '单', digits: 0 },
  { title: '客单价', measure: row => row[3] / row[1] / 100, unit: '雷亚尔', digits: 2 },
  { title: '每单件数', measure: row => row[4] / row[1], unit: '件', digits: 3 },
  { title: '件均金额', measure: row => row[3] / row[4] / 100, unit: '雷亚尔', digits: 2 },
]

const fact = computed(() => props.report.evidence?.[0]?.data)
const chartable = computed(() => {
  const f = fact.value
  return Boolean(f && f.columns?.slice(0, 5).join() === 'month,orders,priced,cents,units' &&
    f.rows.length === 2 && !f.rows.some(row => !row[1] || !row[4] || row[1] !== row[2] || row[3] == null))
})
const bars = computed(() => {
  if (!chartable.value) return []
  const metric = metrics[active.value]
  const values = fact.value.rows.map(metric.measure)
  const maximum = Math.max(...values, 1)
  return values.map((value, i) => ({
    month: fact.value.rows[i][0],
    width: (100 * value / maximum) + '%',
    label: value.toLocaleString('zh-CN', { minimumFractionDigits: metric.digits, maximumFractionDigits: metric.digits }) + ' ' + metric.unit,
  }))
})
watch(chartable, ok => { if (ok) active.value = 0 })
</script>

<template>
  <figure class="sales-comparison" v-if="chartable">
    <figcaption>两月库内记录对比 · 证据 1</figcaption>
    <div class="metrics" role="group" aria-label="对比指标">
      <button
        v-for="(metric, i) in metrics"
        :key="metric.title"
        type="button"
        :aria-pressed="i === active"
        @click="active = i"
      >{{ metric.title }}</button>
    </div>
    <div class="bars" aria-live="polite">
      <div v-for="(bar, i) in bars" :key="i">
        <span>{{ bar.month }}</span>
        <span><i :style="{ width: bar.width }"></i></span>
        <strong>{{ bar.label }}</strong>
      </div>
    </div>
  </figure>
</template>
