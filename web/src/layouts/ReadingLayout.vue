<script setup lang="ts">
/**
 * 阅读布局：章节目录 + 正文 + 助教。
 * 根据实际可用宽度决定三列/双列/覆盖抽屉，不把正文挤成窄条。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    tocOpen: boolean
    assistantOpen: boolean
    tocWidth?: number
    assistantWidth?: number
  }>(),
  { tocWidth: 240, assistantWidth: 360 },
)
const emit = defineEmits<{
  (e: 'update:toc-open', value: boolean): void
  (e: 'update:assistant-open', value: boolean): void
}>()

const root = ref<HTMLDivElement | null>(null)
const width = ref(typeof window === 'undefined' ? 1440 : window.innerWidth)
const tocDrawer = ref(false)
const assistantDrawer = ref(false)
let observer: ResizeObserver | null = null

onMounted(() => {
  if (root.value && typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver((entries) => {
      width.value = entries[0]?.contentRect.width ?? width.value
    })
    observer.observe(root.value)
  }
})
onBeforeUnmount(() => observer?.disconnect())

const narrow = computed(() => width.value < 960)
const wide = computed(() => width.value >= 1280)
// 960px 以上允许目录与正文并排；960-1279 打开助教时自动收起目录，避免正文被挤成窄条。
const showInlineToc = computed(() => props.tocOpen && !narrow.value)
const showInlineAssistant = computed(() => props.assistantOpen && !narrow.value)

watch(
  () => props.assistantOpen,
  (open) => {
    if (open && !wide.value && !narrow.value && props.tocOpen) {
      emit('update:toc-open', false)
    }
  },
)

watch(
  () => props.tocOpen,
  (open) => {
    if (open && !wide.value && !narrow.value && props.assistantOpen) {
      emit('update:assistant-open', false)
    }
    if (narrow.value) {
      tocDrawer.value = open
      if (open) assistantDrawer.value = false
    } else {
      tocDrawer.value = false
    }
  },
  { immediate: true },
)

watch(
  () => props.assistantOpen,
  (open) => {
    if (narrow.value) {
      assistantDrawer.value = open
      if (open) tocDrawer.value = false
    } else {
      assistantDrawer.value = false
    }
  },
  { immediate: true },
)

watch(narrow, (isNarrow) => {
  if (isNarrow) {
    tocDrawer.value = props.tocOpen
    assistantDrawer.value = props.assistantOpen
  } else {
    tocDrawer.value = false
    assistantDrawer.value = false
  }
})

function closeTocDrawer(): void {
  tocDrawer.value = false
  emit('update:toc-open', false)
}

function closeAssistantDrawer(): void {
  assistantDrawer.value = false
  emit('update:assistant-open', false)
}
</script>

<template>
  <div
    ref="root"
    class="reading-layout"
    :class="{ 'is-narrow': narrow, 'is-wide': wide }"
    :style="{
      '--toc-width': `${tocWidth}px`,
      '--assistant-width': `${assistantWidth}px`,
    }"
  >
    <aside v-if="showInlineToc" class="reading-toc" aria-label="章节目录">
      <slot name="toc" />
    </aside>
    <section class="reading-main" aria-label="阅读正文">
      <slot />
    </section>
    <aside v-if="showInlineAssistant" class="reading-assistant" aria-label="AI 助教">
      <slot name="assistant" />
    </aside>

    <el-drawer
      v-if="narrow"
      v-model="tocDrawer"
      direction="ltr"
      size="280px"
      title="章节目录"
      @closed="closeTocDrawer"
    >
      <slot name="toc" />
    </el-drawer>
    <el-drawer
      v-if="narrow"
      v-model="assistantDrawer"
      direction="rtl"
      size="min(360px, 92vw)"
      :with-header="false"
      @closed="closeAssistantDrawer"
    >
      <slot name="assistant" />
    </el-drawer>
  </div>
</template>

<style scoped>
.reading-layout {
  display: flex;
  align-items: stretch;
  height: 100%;
  min-height: 0;
  background: var(--mm-bg);
}

.reading-toc {
  width: var(--toc-width);
  flex: none;
  min-height: 0;
  overflow-y: auto;
  background: var(--mm-surface);
  border-right: 1px solid var(--mm-border);
}

.reading-main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.reading-assistant {
  width: var(--assistant-width);
  flex: none;
  min-height: 0;
  overflow: hidden;
  background: var(--mm-surface);
  border-left: 1px solid var(--mm-border);
  display: flex;
  flex-direction: column;
}

.reading-layout :deep(.el-drawer__body) {
  padding: 0;
  overflow-y: auto;
}
</style>
