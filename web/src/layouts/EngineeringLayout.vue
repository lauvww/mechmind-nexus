<script setup lang="ts">
/**
 * 工程工作区布局：左侧停靠 + 中央画布 + 右侧停靠，可拖动/键盘调宽并恢复默认。
 * 宽度不足时先自动收起右栏，再窄时左栏改抽屉，中央始终保留可用宽度。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    leftWidth?: number
    rightWidth?: number
    minLeft?: number
    maxLeft?: number
    minRight?: number
    maxRight?: number
    minCenter?: number
    storageKey: string
    leftTitle?: string
    rightTitle?: string
    leftOpen?: boolean
    rightOpen?: boolean
  }>(),
  {
    leftWidth: 256,
    rightWidth: 288,
    minLeft: 208,
    maxLeft: 360,
    minRight: 240,
    maxRight: 400,
    minCenter: 640,
    leftOpen: true,
    rightOpen: true,
  },
)

const root = ref<HTMLDivElement | null>(null)
const width = ref(typeof window === 'undefined' ? 1440 : window.innerWidth)
const leftW = ref(props.leftWidth)
const rightW = ref(props.rightWidth)
const leftOpen = ref(props.leftOpen)
const rightOpen = ref(props.rightOpen)
const leftDrawer = ref(false)
const rightDrawer = ref(false)
let observer: ResizeObserver | null = null

const storageKey = computed(() => `mm_eng_layout_${props.storageKey}`)

onMounted(() => {
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey.value) || 'null') as
      | { left?: number; right?: number }
      | null
    if (saved?.left && saved.left >= props.minLeft && saved.left <= props.maxLeft) leftW.value = saved.left
    if (saved?.right && saved.right >= props.minRight && saved.right <= props.maxRight) rightW.value = saved.right
  } catch {
    /* ignore */
  }
  if (root.value && typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver((entries) => {
      width.value = entries[0]?.contentRect.width ?? width.value
    })
    observer.observe(root.value)
  }
})

onBeforeUnmount(() => observer?.disconnect())

watch([leftW, rightW], () => {
  try {
    sessionStorage.setItem(storageKey.value, JSON.stringify({ left: leftW.value, right: rightW.value }))
  } catch {
    /* ignore */
  }
})

const leftIsDrawer = computed(() => width.value < 900)
const rightAutoHidden = computed(
  () => width.value < leftW.value + rightW.value + props.minCenter,
)
const showLeftInline = computed(() => leftOpen.value && !leftIsDrawer.value)
const showRightInline = computed(() => rightOpen.value && !rightAutoHidden.value)
const showLeftDrawerButton = computed(() => leftIsDrawer.value && leftOpen.value)
const showRightDrawerButton = computed(() => rightOpen.value && rightAutoHidden.value)

function clampLeft(value: number): number {
  const maxByCenter = width.value - rightW.value - props.minCenter
  return Math.max(props.minLeft, Math.min(Math.min(props.maxLeft, maxByCenter), value))
}

function clampRight(value: number): number {
  const maxByCenter = width.value - leftW.value - props.minCenter
  return Math.max(props.minRight, Math.min(Math.min(props.maxRight, maxByCenter), value))
}

function startResize(side: 'left' | 'right', event: PointerEvent): void {
  event.preventDefault()
  const startX = event.clientX
  const start = side === 'left' ? leftW.value : rightW.value
  const target = event.currentTarget as HTMLElement | null
  target?.setPointerCapture?.(event.pointerId)
  const move = (e: PointerEvent): void => {
    const delta = e.clientX - startX
    if (side === 'left') leftW.value = clampLeft(start + delta)
    else rightW.value = clampRight(start - delta)
  }
  const up = (): void => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}

function onResizeKey(side: 'left' | 'right', event: KeyboardEvent): void {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  event.preventDefault()
  const delta = event.key === 'ArrowRight' ? 16 : -16
  if (side === 'left') leftW.value = clampLeft(leftW.value + delta)
  else rightW.value = clampRight(rightW.value - delta)
}

function resetLayout(): void {
  leftW.value = props.leftWidth
  rightW.value = props.rightWidth
  try {
    sessionStorage.removeItem(storageKey.value)
  } catch {
    /* ignore */
  }
}

function openLeftDrawer(): void {
  rightDrawer.value = false
  leftDrawer.value = true
}

function openRightDrawer(): void {
  leftDrawer.value = false
  rightDrawer.value = true
}

function closeLeftDrawer(): void {
  leftDrawer.value = false
}

function closeRightDrawer(): void {
  rightDrawer.value = false
}
</script>

<template>
  <div ref="root" class="eng-layout">
    <div v-if="$slots.header || showLeftDrawerButton || showRightDrawerButton" class="eng-header">
      <div class="eng-header-slot"><slot name="header" /></div>
      <div v-if="showLeftDrawerButton || showRightDrawerButton" class="eng-floating-tools">
        <el-button v-if="showLeftDrawerButton" size="small" @click="openLeftDrawer">
          {{ leftTitle || '左栏' }}
        </el-button>
        <el-button v-if="showRightDrawerButton" size="small" @click="openRightDrawer">
          {{ rightTitle || '右栏' }}
        </el-button>
        <el-button size="small" text title="恢复默认面板宽度" @click="resetLayout">恢复布局</el-button>
      </div>
    </div>
    <div class="eng-body">
      <aside
        v-if="showLeftInline"
        class="eng-side eng-left"
        :style="{ width: `${leftW}px` }"
        :aria-label="leftTitle || '左侧面板'"
      >
        <slot name="left" />
      </aside>
      <div
        v-if="showLeftInline"
        class="eng-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整左侧面板宽度"
        tabindex="0"
        @pointerdown="startResize('left', $event)"
        @keydown="onResizeKey('left', $event)"
      ></div>

      <section class="eng-center"><slot /></section>

      <div
        v-if="showRightInline"
        class="eng-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整右侧面板宽度"
        tabindex="0"
        @pointerdown="startResize('right', $event)"
        @keydown="onResizeKey('right', $event)"
      ></div>
      <aside
        v-if="showRightInline"
        class="eng-side eng-right"
        :style="{ width: `${rightW}px` }"
        :aria-label="rightTitle || '右侧面板'"
      >
        <slot name="right" />
      </aside>

    </div>

    <el-drawer
      v-if="leftIsDrawer"
      v-model="leftDrawer"
      direction="ltr"
      size="min(320px, 88vw)"
      :title="leftTitle || '左侧面板'"
      @closed="closeLeftDrawer"
    >
      <slot name="left" />
    </el-drawer>
    <el-drawer
      v-if="rightAutoHidden"
      v-model="rightDrawer"
      direction="rtl"
      size="min(360px, 90vw)"
      :title="rightTitle || '右侧面板'"
      @closed="closeRightDrawer"
    >
      <slot name="right" />
    </el-drawer>
  </div>
</template>

<style scoped>
.eng-layout {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--mm-surface);
}

.eng-header {
  flex: none;
  min-height: 48px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 12px;
  background: var(--mm-surface);
  border-bottom: 1px solid var(--mm-border);
  flex-wrap: wrap;
}

.eng-header-slot {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.eng-body {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: stretch;
  position: relative;
}

.eng-side {
  flex: none;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: var(--mm-surface);
  overflow: hidden;
}

.eng-left {
  border-right: 1px solid var(--mm-border);
}

.eng-right {
  border-left: 1px solid var(--mm-border);
}

.eng-center {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--mm-canvas-bg);
}

.eng-resizer {
  flex: none;
  width: 5px;
  margin: 0 -2px;
  cursor: col-resize;
  z-index: 5;
  position: relative;
}

.eng-resizer::after {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 2px;
  width: 1px;
  background: transparent;
  transition: background-color var(--mm-duration-fast);
}

.eng-resizer:hover::after,
.eng-resizer:focus-visible::after {
  background: var(--mm-primary);
}

.eng-floating-tools {
  flex: none;
  display: flex;
  align-items: center;
  gap: 4px;
  background: var(--mm-surface);
}

.eng-layout :deep(.el-drawer__body) {
  padding: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
}
</style>
