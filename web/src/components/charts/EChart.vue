<script setup lang="ts">
/** ECharts 按需封装：真实容器尺寸后初始化，ResizeObserver 适配，卸载 dispose。 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, ScatterChart } from 'echarts/charts'
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  MarkPointComponent,
  TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsOption } from 'echarts'

echarts.use([
  LineChart,
  BarChart,
  ScatterChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
  MarkLineComponent,
  MarkPointComponent,
  CanvasRenderer,
])

const props = withDefaults(
  defineProps<{
    option: EChartsOption
    height?: number | string
    ariaLabel?: string
  }>(),
  { height: 240, ariaLabel: '数据图表' },
)
const emit = defineEmits<{ (e: 'chart-click', payload: unknown): void }>()

const el = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null
let observer: ResizeObserver | null = null

function render(): void {
  if (!el.value) return
  if (!chart) {
    chart = echarts.init(el.value, undefined, { renderer: 'canvas' })
    // 用 ZRender 的点击坐标换算数据坐标：折线 symbol 很小，直接点中采样点很难；
    // 父组件仅会在确实能从 x 定位业务状态时响应（例如曲线 x 为输入转角）。
    chart.getZr().on('click', (event) => {
      if (!chart || !el.value) return
      const px = event.offsetX
      const py = event.offsetY
      // 曲线封装显式给出数字网格边距与轴范围：直接按同一坐标映射换算，
      // 不依赖 ECharts 在不同点击时机下的 finder 行为。
      const opt = chart.getOption() as {
        grid?: Array<Record<string, unknown>>
        xAxis?: Array<Record<string, unknown>>
        yAxis?: Array<Record<string, unknown>>
      }
      const grid = opt.grid?.[0] ?? {}
      const xAxis = opt.xAxis?.[0] ?? {}
      const yAxis = opt.yAxis?.[0] ?? {}
      const left = Number(grid.left)
      const right = Number(grid.right)
      const top = Number(grid.top)
      const bottom = Number(grid.bottom)
      const xMin = Number(xAxis.min)
      const xMax = Number(xAxis.max)
      const yMin = Number(yAxis.min)
      const yMax = Number(yAxis.max)
      const w = el.value.clientWidth
      const h = el.value.clientHeight
      if (
        [left, right, top, bottom, xMin, xMax, yMin, yMax].every(Number.isFinite) &&
        w - left - right > 0 &&
        h - top - bottom > 0
      ) {
        const x = xMin + ((px - left) / (w - left - right)) * (xMax - xMin)
        const y = yMax - ((py - top) / (h - top - bottom)) * (yMax - yMin)
        emit('chart-click', { data: [x, y] })
      }
    })
  }
  chart.setOption(props.option, { notMerge: true })
}

onMounted(() => {
  render()
  if (typeof ResizeObserver !== 'undefined' && el.value) {
    observer = new ResizeObserver(() => chart?.resize())
    observer.observe(el.value)
  }
})

watch(
  () => props.option,
  () => render(),
  { deep: true },
)

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div
    ref="el"
    class="echart-host"
    role="img"
    :aria-label="ariaLabel"
    :style="{ height: typeof height === 'number' ? `${height}px` : height }"
  ></div>
</template>

<style scoped>
.echart-host {
  width: 100%;
  min-height: 120px;
}
</style>
