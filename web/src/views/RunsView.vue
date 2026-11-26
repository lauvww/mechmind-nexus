<script setup lang="ts">
/**
 * 执行轨迹：列表 + 详情（含全量 trace、输入输出、引用）。
 * 管理员可切换到"全站"视角用于督导。
 */
import { onMounted, ref } from 'vue'
import * as mech from '@/api/mechmind'
import { useAuthStore } from '@/stores/auth'
import TracePanel from '@/components/TracePanel.vue'
import CitationList from '@/components/CitationList.vue'
import type { AgentRun, Citation, TraceEvent } from '@/api/types'

const auth = useAuthStore()
const runs = ref<AgentRun[]>([])
const loading = ref(false)
const agentType = ref('')
const status = ref('')
const scope = ref<'self' | 'all'>('self')

const detailVisible = ref(false)
const detail = ref<AgentRun | null>(null)

const AGENT_LABEL: Record<string, string> = {
  profile: '画像',
  resource: '资源',
  path: '路径',
  tutor: '辅导',
  assess: '评估',
}

onMounted(() => load())

const PAGE_SIZE = 50
/** 已加载条数：轨迹是排障入口，只有"最近 50 条"会让更早的失败无法追溯。 */
const loaded = ref(0)

async function load(reset = true): Promise<void> {
  loading.value = true
  try {
    const rows = await mech.listRuns({
      agent_type: agentType.value || undefined,
      status: status.value || undefined,
      scope: scope.value,
      limit: PAGE_SIZE,
      offset: reset ? 0 : runs.value.length,
    })
    runs.value = reset ? rows : [...runs.value, ...rows]
    loaded.value = rows.length
  } finally {
    loading.value = false
  }
}

async function loadMore(): Promise<void> {
  await load(false)
}

async function open(run: AgentRun): Promise<void> {
  detail.value = await mech.getRun(run.id)
  detailVisible.value = true
}

function statusType(value: string): string {
  if (value === 'succeeded') return 'success'
  if (value === 'degraded') return 'warning'
  if (value === 'refused') return 'info'
  return 'danger'
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div>
        <h2>执行轨迹</h2>
        <div class="mm-muted sub">每一次 Agent 运行都可追溯：检索 → LLM → 校验 → 落库</div>
      </div>
    </div>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="filters">
          <el-select v-model="agentType" clearable placeholder="全部 Agent" size="small" style="width: 140px" @change="load">
            <el-option v-for="(label, key) in AGENT_LABEL" :key="key" :label="label" :value="key" />
          </el-select>
          <el-select v-model="status" clearable placeholder="全部状态" size="small" style="width: 130px" @change="load">
            <el-option label="成功" value="succeeded" />
            <el-option label="降级" value="degraded" />
            <el-option label="拒答" value="refused" />
            <el-option label="失败" value="failed" />
          </el-select>
          <el-radio-group v-if="auth.isAdmin" v-model="scope" size="small" @change="load">
            <el-radio-button value="self">我的</el-radio-button>
            <el-radio-button value="all">全站</el-radio-button>
          </el-radio-group>
        </div>
      </template>

      <el-table v-loading="loading" :data="runs" size="small">
        <el-table-column prop="id" label="#" width="70" />
        <el-table-column label="Agent" width="90">
          <template #default="{ row }">{{ AGENT_LABEL[row.agent_type] ?? row.agent_type }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="(statusType(row.status) as any)" effect="plain">
              {{ row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="轨迹" width="70">
          <template #default="{ row }">{{ row.trace_steps ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="引用" width="70">
          <template #default="{ row }">{{ row.citation_count ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="Token" width="120">
          <template #default="{ row }">
            {{ (row.prompt_tokens ?? 0) + (row.completion_tokens ?? 0) }}
          </template>
        </el-table-column>
        <el-table-column label="错误/原因" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.error || '—' }}</template>
        </el-table-column>
        <el-table-column label="开始时间" width="170">
          <template #default="{ row }">{{ row.started_at ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="80">
          <template #default="{ row }">
            <el-button text size="small" @click="open(row)">详情</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!loading && !runs.length" description="还没有运行记录" :image-size="70" />
      <div v-if="runs.length && loaded === PAGE_SIZE" class="more">
        <el-button :loading="loading" @click="loadMore">加载更多</el-button>
      </div>
    </el-card>

    <el-drawer v-model="detailVisible" title="运行详情" size="46%">
      <template v-if="detail">
        <el-descriptions :column="2" border size="small" class="desc">
          <el-descriptions-item label="运行 ID">{{ detail.id }}</el-descriptions-item>
          <el-descriptions-item label="Agent">{{ AGENT_LABEL[detail.agent_type] ?? detail.agent_type }}</el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag size="small" :type="(statusType(detail.status) as any)" effect="plain">{{ detail.status }}</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="课程">{{ detail.course_uuid ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="Prompt tokens">{{ detail.prompt_tokens }}</el-descriptions-item>
          <el-descriptions-item label="Completion tokens">{{ detail.completion_tokens }}</el-descriptions-item>
          <el-descriptions-item label="成本 (USD)">{{ detail.cost_usd }}</el-descriptions-item>
          <el-descriptions-item label="错误">{{ detail.error || '—' }}</el-descriptions-item>
        </el-descriptions>

        <h4>执行轨迹</h4>
        <TracePanel :events="(detail.trace ?? []) as TraceEvent[]" />

        <h4>输入</h4>
        <pre class="mm-mono json">{{ JSON.stringify(detail.input ?? {}, null, 2) }}</pre>

        <h4>输出</h4>
        <pre class="mm-mono json">{{ JSON.stringify(detail.output ?? {}, null, 2) }}</pre>

        <template v-if="detail.citations?.length">
          <h4>引用</h4>
          <CitationList :citations="detail.citations as Citation[]" />
        </template>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.more {
  display: flex;
  justify-content: center;
  padding: 12px 0 4px;
}

.sub {
  font-size: 13px;
  margin-top: 4px;
}

.block {
  border-radius: var(--mm-radius);
}

.filters {
  display: flex;
  gap: 10px;
  align-items: center;
}

.desc {
  margin-bottom: 14px;
}

h4 {
  margin: 16px 0 8px;
  font-size: 14px;
}

.json {
  background: #fafbfc;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 10px;
  max-height: 260px;
  overflow: auto;
  white-space: pre-wrap;
}
</style>
