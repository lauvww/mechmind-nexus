<script setup lang="ts">
/** 真实采样曲线图（轻量 SVG，无图表库依赖；只画传入的真实数据点）。 */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    points: Array<{ x: number; y: number }>
    xLabel?: string
    yLabel?: string
    xUnit?: string
    yUnit?: string
    failed?: { index: number; angleDeg: number; message: string } | null
    source?: string
    color?: string
    height?: number
    equalAspect?: boolean
  }>(),
  {
    xLabel: 'x',
    yLabel: 'y',
    xUnit: '',
    yUnit: '',
    failed: null,
    source: '',
    color: '#2563eb',
    height: 230,
    equalAspect: false,
  },
)

const W = 500
const H = computed(() => props.height)
const M = { left: 62, right: 20, top: 18, bottom: 46 }

const bounds = computed(() => {
  const pts = props.points.filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y))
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

function sx(x: number): number {
  const b = bounds.value!
  return M.left + ((x - b.xMin) / (b.xMax - b.xMin)) * (W - M.left - M.right)
}

function sy(y: number): number {
  const b = bounds.value!
  return H.value - M.bottom - ((y - b.yMin) / (b.yMax - b.yMin)) * (H.value - M.top - M.bottom)
}

const polyline = computed(() => {
  if (!bounds.value) return ''
  return props.points
    .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y))
    .map((p, i) => `${i === 0 ? 'M' : 'L'}${sx(p.x).toFixed(2)},${sy(p.y).toFixed(2)}`)
    .join(' ')
})

const xTicks = computed(() => {
  const b = bounds.value
  if (!b) return []
  return Array.from({ length: 5 }, (_, i) => {
    const value = b.xMin + ((b.xMax - b.xMin) * i) / 4
    return { value, x: sx(value), label: fmt(value) }
  })
})

const yTicks = computed(() => {
  const b = bounds.value
  if (!b) return []
  return Array.from({ length: 5 }, (_, i) => {
    const value = b.yMin + ((b.yMax - b.yMin) * i) / 4
    return { value, y: sy(value), label: fmt(value) }
  })
})

const minMax = computed(() => {
  if (!bounds.value) return null
  const ys = props.points.map((p) => p.y)
  const xs = props.points.map((p) => p.x)
  return {
    xMin: Math.min(...xs),
    xMax: Math.max(...xs),
    yMin: Math.min(...ys),
    yMax: Math.max(...ys),
  }
})

function fmt(value: number): string {
  if (Math.abs(value) >= 100) return value.toFixed(0)
  if (Math.abs(value) >= 10) return value.toFixed(1)
  return value.toFixed(2)
}
</script>

<template>
  <div class="curve-wrap">
    <svg :viewBox="`0 0 ${W} ${H}`" class="curve-svg" preserveAspectRatio="xMidYMid meet">
      <rect x="0" y="0" :width="W" :height="H" fill="#ffffff" rx="6" />
      <template v-if="bounds">
        <g v-for="tick in yTicks" :key="`y-${tick.value}`">
          <line
            :x1="M.left"
            :x2="W - M.right"
            :y1="tick.y"
            :y2="tick.y"
            stroke="#e5e7eb"
            stroke-width="1"
            :stroke-dasharray="tick.value === 0 ? '0' : '3 3'"
          />
          <text :x="M.left - 8" :y="tick.y + 3.5" text-anchor="end" class="tick">{{ tick.label }}</text>
        </g>
        <g v-for="tick in xTicks" :key="`x-${tick.value}`">
          <line
            :x1="tick.x"
            :x2="tick.x"
            :y1="M.top"
            :y2="H - M.bottom"
            stroke="#eef0f3"
            stroke-width="1"
          />
          <text :x="tick.x" :y="H - M.bottom + 16" text-anchor="middle" class="tick">{{ tick.label }}</text>
        </g>
        <line :x1="M.left" :x2="M.left" :y1="M.top" :y2="H - M.bottom" stroke="#94a3b8" />
        <line :x1="M.left" :x2="W - M.right" :y1="H - M.bottom" :y2="H - M.bottom" stroke="#94a3b8" />
        <path :d="polyline" fill="none" :stroke="color" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round" />
        <text :x="W / 2" :y="H - 8" text-anchor="middle" class="axis-label">
          {{ xLabel }}{{ xUnit ? ` (${xUnit})` : '' }}
        </text>
        <text
          :x="14"
          :y="H / 2"
          text-anchor="middle"
          class="axis-label"
          :transform="`rotate(-90 14 ${H / 2})`"
        >
          {{ yLabel }}{{ yUnit ? ` (${yUnit})` : '' }}
        </text>
        <g v-if="failed" :transform="`translate(${M.left + 10}, ${M.top + 14})`">
          <rect x="0" y="0" width="230" height="24" rx="4" fill="#fef2f2" stroke="#fca5a5" />
          <text x="8" y="16" class="fail-text">求解在 {{ failed.angleDeg }}° 失败（无插值）</text>
        </g>
      </template>
      <text v-else :x="W / 2" :y="H / 2" text-anchor="middle" class="empty">暂无真实采样数据</text>
    </svg>
    <div v-if="minMax" class="curve-meta">
      <span>采样点 {{ points.length }}</span>
      <span>
        {{ xLabel }} {{ minMax.xMin.toFixed(1) }} ~ {{ minMax.xMax.toFixed(1) }}{{ xUnit }}
      </span>
      <span>
        {{ yLabel }} 范围 {{ fmt(minMax.yMin) }} ~ {{ fmt(minMax.yMax) }}{{ yUnit }}
      </span>
      <span v-if="failed" class="fail-inline">失败：{{ failed.message }}</span>
    </div>
  </div>
</template>

<style scoped>
.curve-wrap {
  width: 100%;
}
.curve-svg {
  width: 100%;
  display: block;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: #fff;
}
.tick {
  font-size: 9px;
  fill: #64748b;
}
.axis-label {
  font-size: 10px;
  fill: #334155;
  font-weight: 600;
}
.fail-text {
  font-size: 9px;
  fill: #b91c1c;
}
.empty {
  font-size: 11px;
  fill: #94a3b8;
}
.curve-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin-top: 4px;
  font-size: 11px;
  color: var(--mm-muted);
}
.fail-inline {
  color: #b91c1c;
}
</style>
