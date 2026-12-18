<script setup lang="ts">
/**
 * 动画脚本卡片：分镜时间轴（标题 / 时长 / 旁白 / 描述）。
 *
 * 当前只展示分镜脚本：这里只呈现脚本本身，不接 3D 渲染
 * `Asset3DViewer.vue`。总时长按场景累加，供演示时讲"分镜—时长"对应关系。
 */
import { computed } from 'vue'
import MarkdownView from '@/components/MarkdownView.vue'
import { normalizeAnimation } from '@/utils/resourceContent'

const props = defineProps<{ content: Record<string, unknown> }>()

const animation = computed(() => normalizeAnimation(props.content))
const totalSeconds = computed(() =>
  animation.value.scenes.reduce((total, scene) => total + scene.duration_seconds, 0),
)

function formatDuration(seconds: number): string {
  if (seconds < 60) return `${seconds} 秒`
  const minutes = Math.floor(seconds / 60)
  const rest = seconds % 60
  return rest ? `${minutes} 分 ${rest} 秒` : `${minutes} 分`
}

function sceneType(index: number): string {
  return index === 0 ? 'primary' : index === animation.value.scenes.length - 1 ? 'success' : ''
}
</script>

<template>
  <div class="animation-resource">
    <div class="anim-head">
      <div>
        <span class="anim-label">分镜脚本</span>
        <span class="mm-muted">共 {{ animation.scenes.length }} 镜 · 总时长 {{ formatDuration(totalSeconds) }}</span>
      </div>
      <el-tag size="small" type="info" effect="plain">当前为分镜脚本</el-tag>
    </div>

    <el-timeline v-if="animation.scenes.length" class="timeline">
      <el-timeline-item
        v-for="(scene, index) in animation.scenes"
        :key="index"
        :type="sceneType(index)"
        :hollow="index !== 0"
        :timestamp="`镜 ${index + 1} · ${formatDuration(scene.duration_seconds)}`"
        placement="top"
      >
        <div class="scene">
          <div class="scene-title">{{ scene.title || `场景 ${index + 1}` }}</div>

          <div v-if="scene.description" class="scene-block">
            <div class="block-label">画面描述</div>
            <MarkdownView :content="scene.description" compact />
          </div>

          <div v-if="scene.narration" class="scene-block narration">
            <div class="block-label">
              <el-icon><Microphone /></el-icon>
              <span>旁白</span>
            </div>
            <div class="narration-text">{{ scene.narration }}</div>
          </div>
        </div>
      </el-timeline-item>
    </el-timeline>

    <el-empty v-else description="没有分镜" :image-size="60" />
  </div>
</template>

<style scoped>
.anim-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.anim-label {
  font-weight: 600;
  margin-right: 8px;
}

.anim-head .mm-muted {
  font-size: 12px;
}

.timeline {
  padding-left: 4px;
}

.scene {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 12px 14px;
  background: var(--mm-surface);
}

.scene-title {
  font-weight: 600;
  font-size: 14px;
  margin-bottom: 8px;
}

.scene-block + .scene-block {
  margin-top: 10px;
}

.block-label {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  color: var(--mm-muted);
  margin-bottom: 3px;
}

.narration {
  border-left: 3px solid var(--mm-info-border);
  background: var(--mm-info-bg);
  border-radius: 0 6px 6px 0;
  padding: 8px 10px;
}

.narration-text {
  font-size: 13px;
  line-height: 1.7;
  color: var(--mm-text-secondary);
}
</style>
