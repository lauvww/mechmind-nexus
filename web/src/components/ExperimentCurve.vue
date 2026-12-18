<script setup lang="ts">
/** 真实采样曲线图（ECharts）：只画传入的真实数据点，断点保留，不平滑、不补点。 */
import { computed } from 'vue'
import type { EChartsOption } from 'echarts'
import EChart from '@/components/charts/EChart.vue'

const props = withDefaults(
  defineProps<{
    points: Array<{ x: number; y: number }>
    xLabel?: string
    yLabel?: string
    xUnit?: string
    yUnit?: string
    failed?: { index: number; angleDeg: number; message: string } | null
    color?: string
    height?: number
    title?: string
    /** XY 同单位轨迹：保持相同比例尺并铺成等宽正方形绘图区。 */
    equalAspect?: boolean
    /** 允许点击采样点发出真实 x/y。 */
    clickable?: boolean
  }>(),
  {
    xLabel: 'x',
    yLabel: 'y',
    xUnit: '',
    yUnit: '',
    failed: null,
    color: '#087E8B',
    height: 230,
    equalAspect: false,
    clickable: false,
  },
)
const emit = defineEmits<{ (e: 'point-click', point: { x: number; y: number }): void }>()

const validPoints = computed(() =>
  props.points.map((p) => ({
    x: Number.isFinite(p.x) ? p.x : null,
    y: Number.isFinite(p.y) ? p.y : null,
  })),
)

const bounds = computed(() => {
  const pts = validPoints.value.filter(
    (p): p is { x: number; y: number } => p.x !== null && p.y !== null,
  )
  if (!pts.length) return null
  let xMin = Infinity
  let xMax = -Infinity
  let yMin = Infinity
  let yMax = -Infinity
  for (const p of pts) {
    if (p.x < xMin) xMin = p.x
    if (p.x > xMax) xMax = p.x
    if (p.y < yMin) yMin = p.y
    if (p.y > yMax) yMax = p.y
  }
  if (Math.abs(xMax - xMin) < 1e-9) {
    xMin -= 1
    xMax += 1
  }
  if (Math.abs(yMax - yMin) < 1e-9) {
    const pad = Math.max(1, Math.abs(yMax) * 0.1)
    yMin -= pad
    yMax += pad
  } else {
    const pad = (yMax - yMin) * 0.08
    yMin -= pad
    yMax += pad
  }
  return { xMin, xMax, yMin, yMax }
})

function fmt(value: number): string {
  if (Math.abs(value) >= 100) return value.toFixed(0)
  if (Math.abs(value) >= 10) return value.toFixed(1)
  return value.toFixed(2)
}

const minMax = computed(() => {
  const xs = validPoints.value.filter((p) => p.x !== null).map((p) => p.x as number)
  const ys = validPoints.value.filter((p) => p.y !== null).map((p) => p.y as number)
  if (!xs.length || !ys.length) return null
  return {
    xMin: Math.min(...xs),
    xMax: Math.max(...xs),
    yMin: Math.min(...ys),
    yMax: Math.max(...ys),
  }
})

function unitText(unit: string): string {
  return unit === 'deg' ? '°' : unit
}

const xUnitText = computed(() => unitText(props.xUnit))
const yUnitText = computed(() => unitText(props.yUnit))

const axisName = computed(() => ({
  x: `${props.xLabel}${xUnitText.value ? ` (${xUnitText.value})` : ''}`,
  y: `${props.yLabel}${yUnitText.value ? ` (${yUnitText.value})` : ''}`,
}))

const plotBounds = computed(() => {
  const b = bounds.value
  if (!b) return null
  if (!props.equalAspect) return b
  const xSpan = b.xMax - b.xMin
  const ySpan = b.yMax - b.yMin
  const span = Math.max(xSpan, ySpan)
  const xMid = (b.xMin + b.xMax) / 2
  const yMid = (b.yMin + b.yMax) / 2
  return {
    xMin: xMid - span / 2,
    xMax: xMid + span / 2,
    yMin: yMid - span / 2,
    yMax: yMid + span / 2,
  }
})

function onChartClick(payload: unknown): void {
  if (!props.clickable) return
  const data = (payload as { data?: unknown })?.data
  if (!Array.isArray(data) || data.length < 2) return
  const x = Number(data[0])
  const y = Number(data[1])
  if (Number.isFinite(x) && Number.isFinite(y)) emit('point-click', { x, y })
}

const option = computed<EChartsOption>(() => {
  const b = plotBounds.value
  const data = validPoints.value.map((p) => [p.x, p.y])
  return {
    animation: false,
    grid: props.equalAspect
      ? { left: 46, right: 46, top: 46, bottom: 46, containLabel: false }
      : { left: 58, right: 18, top: 18, bottom: 42, containLabel: false },
    tooltip: {
      trigger: 'axis',
      confine: true,
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params]
        const first = list[0] as { value?: [number | null, number | null]; dataIndex?: number } | undefined
        if (!first || !Array.isArray(first.value)) return ''
        const [x, y] = first.value
        const xText = x === null || x === undefined ? '—' : fmt(Number(x))
        const yText = y === null || y === undefined ? '—' : fmt(Number(y))
        return `${axisName.value.x}: ${xText}<br/>${axisName.value.y}: ${yText}`
      },
    },
    xAxis: {
      type: 'value',
      name: axisName.value.x,
      nameLocation: 'middle',
      nameGap: 28,
      min: b?.xMin,
      max: b?.xMax,
      nameTextStyle: { fontSize: 12, color: '#465C6B' },
      axisLabel: { fontSize: 12, color: '#607380' },
      splitLine: { lineStyle: { color: '#E5EBEE' } },
      axisLine: { lineStyle: { color: '#81929F' } },
    },
    yAxis: {
      type: 'value',
      name: axisName.value.y,
      nameLocation: 'middle',
      nameGap: 44,
      min: b?.yMin,
      max: b?.yMax,
      nameTextStyle: { fontSize: 12, color: '#465C6B' },
      axisLabel: { fontSize: 12, color: '#607380' },
      splitLine: { lineStyle: { color: '#E5EBEE' } },
      axisLine: { lineStyle: { color: '#81929F' } },
    },
    series: [
      {
        type: 'line',
        name: props.yLabel,
        data,
        smooth: false,
        connectNulls: false,
        showSymbol: props.clickable,
        symbolSize: props.clickable ? 4 : 0,
        lineStyle: { color: props.color, width: 2 },
        itemStyle: { color: props.color },
      },
    ],
  }
})
</script>

<template>
  <div class="curve-wrap" :class="{ 'is-equal': equalAspect }">
    <div v-if="title || minMax" class="curve-head">
      <span v-if="title" class="curve-title">{{ title }}</span>
      <span v-if="minMax" class="curve-legend">
        <i class="legend-line" :style="{ background: color }" aria-hidden="true"></i>
        {{ yLabel }} — {{ xLabel }}
      </span>
    </div>
    <div v-if="failed" class="curve-fail" role="status">
      求解在 {{ failed.angleDeg }}° 处中断，后续位置没有插值数据。
    </div>
    <EChart
      v-if="bounds"
      :option="option"
      :height="height"
      :aria-label="`${yLabel} 随 ${xLabel} 变化曲线，采样点 ${points.length} 个`"
      :class="{ 'is-clickable': clickable }"
      @chart-click="onChartClick"
    />
    <div v-else class="curve-empty" role="status">暂无真实采样数据</div>
    <div v-if="minMax" class="curve-meta">
      <span>采样点 {{ points.length }}</span>
      <span>
        {{ xLabel }} {{ minMax.xMin.toFixed(1) }} ~ {{ minMax.xMax.toFixed(1) }}{{ xUnitText }}
      </span>
      <span>
        {{ yLabel }} 范围 {{ fmt(minMax.yMin) }} ~ {{ fmt(minMax.yMax) }}{{ yUnitText }}
      </span>
    </div>
    <details v-if="minMax" class="curve-data">
      <summary>查看数据摘要</summary>
      <div class="curve-table" role="table" :aria-label="`${yLabel} 采样数据`">
        <div class="curve-row curve-row-head" role="row">
          <span role="columnheader">{{ xLabel }}{{ xUnitText ? `（${xUnitText}）` : '' }}</span>
          <span role="columnheader">{{ yLabel }}{{ yUnitText ? `（${yUnitText}）` : '' }}</span>
        </div>
        <div v-for="(point, index) in validPoints" :key="index" class="curve-row" role="row">
          <span role="cell">{{ point.x === null ? '无效' : fmt(point.x) }}</span>
          <span role="cell">{{ point.y === null ? '无效' : fmt(point.y) }}</span>
        </div>
      </div>
    </details>
  </div>
</template>

<style scoped>
.curve-wrap {
  width: 100%;
  min-width: 0;
}

.curve-wrap.is-equal {
  width: min(100%, 300px);
  margin: 0 auto;
}

.curve-wrap.is-equal :deep(.echart-host) {
  aspect-ratio: 1 / 1;
  height: auto !important;
}

.is-clickable :deep(.echart-host) {
  cursor: crosshair;
}

.curve-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}

.curve-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-text);
}

.curve-legend {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--mm-text-secondary);
}

.legend-line {
  width: 16px;
  height: 2px;
  border-radius: 2px;
}

.curve-fail {
  margin-bottom: 6px;
  padding: 5px 8px;
  border: 1px solid var(--mm-warning-border);
  border-radius: 6px;
  background: var(--mm-warning-bg);
  color: var(--mm-warning);
  font-size: 12px;
}

.curve-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 140px;
  border: 1px dashed var(--mm-border);
  border-radius: var(--mm-radius-panel);
  color: var(--mm-text-muted);
  font-size: 13px;
}

.curve-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--mm-text-muted);
  font-variant-numeric: tabular-nums;
}

.curve-data {
  margin-top: 4px;
  font-size: 12px;
  color: var(--mm-text-secondary);
}

.curve-data summary {
  cursor: pointer;
  width: fit-content;
}

.curve-table {
  margin-top: 6px;
  max-height: 160px;
  overflow: auto;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
}

.curve-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  padding: 3px 8px;
  border-bottom: 1px solid var(--mm-border);
  font-variant-numeric: tabular-nums;
}

.curve-row:last-child {
  border-bottom: none;
}

.curve-row-head {
  position: sticky;
  top: 0;
  background: var(--mm-surface-subtle);
  font-weight: 600;
  color: var(--mm-text-secondary);
}
</style>
