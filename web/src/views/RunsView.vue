<script setup lang="ts">
/**
 * 执行轨迹：列表 + 详情（含全量 trace、输入输出、引用）。
 * 管理员可切换到"全站"视角用于督导。
 */
import { onMounted, ref } from 'vue'
import * as mech from '@/api/mechmind'
import { useAuthStore } from '@/stores/auth'
import TracePanel from '@/components/TracePanel.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import CitationList from '@/components/CitationList.vue'
import type { AgentRun, Citation, TraceEvent } from '@/api/types'
import { formatDateTime } from '@/utils/format'

const auth = useAuthStore()
const runs = ref<AgentRun[]>([])
const loading = ref(false)
const agentType = ref('')
const status = ref('')
const scope = ref<'self' | 'all'>('self')

const detailVisible = ref(false)
const detail = ref<AgentRun | null>(null)

const AGENT_LABEL: Record<string, string> = {
  profile: '学习情况',
  resource: '学习资源',
  path: '学习路径',
  tutor: '学习助手',
  assess: '练习测评',
}

const STATUS_TEXT: Record<string, string> = {
  succeeded: '成功',
  degraded: '原文摘录',
  refused: '无法回答',
  failed: '失败',
  running: '处理中',
  cancelled: '已取消',
}

onMounted(() => load())

const PAGE_SIZE = 50
/** 已加载条数：轨迹是排障入口，只有"最近 50 条"会让更早的失败无法追溯。 */
const loaded = ref(0)

let loadSeq = 0

async function load(reset = true): Promise<void> {
  const request = ++loadSeq
  loading.value = true
  try {
    const rows = await mech.listRuns({
      agent_type: agentType.value || undefined,
      status: status.value || undefined,
      scope: scope.value,
      limit: PAGE_SIZE,
      offset: reset ? 0 : runs.value.length,
    })
    if (request !== loadSeq) return
    runs.value = reset ? rows : [...runs.value, ...rows]
    loaded.value = rows.length
  } finally {
    if (request === loadSeq) loading.value = false
  }
}

async function loadMore(): Promise<void> {
  await load(false)
}

async function open(run: AgentRun): Promise<void> {
  detail.value = await mech.getRun(run.id)
  detailVisible.value = true
}

/** 运行原因里不展示底层术语。 */
function readable(text: string | null | undefined): string {
  return (text || '')
    .replace(/课程知识库资料/g, '课程资料')
    .replace(/知识库资料/g, '课程资料')
    .replace(/知识库/g, '课程资料')
    .replace(/检索/g, '查找')
    .replace(/LLM/g, '智能服务')
    .replace(/降级/g, '原文摘录')
}

function statusType(value: string): string {
  if (value === 'succeeded') return 'success'
  if (value === 'degraded') return 'warning'
  if (value === 'refused') return 'info'
  if (value === 'running') return 'warning'
  if (value === 'cancelled') return 'info'
  if (value === 'archived') return 'info'
  return 'danger'
}
</script>

<template>
  <div class="mm-page">
    <PageHeader
      eyebrow="系统管理"
      title="运行记录"
      subtitle="查看学习助手、资源生成、学习路径等功能的真实执行轨迹、引文与错误原因。"
    />

    <el-card shadow="never" class="block">
      <template #header>
        <div class="filters">
          <el-select v-model="agentType" clearable placeholder="全部功能" size="small" style="width: 140px" @change="() => load()">
            <el-option v-for="(label, key) in AGENT_LABEL" :key="key" :label="label" :value="key" />
          </el-select>
          <el-select v-model="status" clearable placeholder="全部状态" size="small" style="width: 130px" @change="() => load()">
            <el-option label="成功" value="succeeded" />
            <el-option label="原文摘录" value="degraded" />
            <el-option label="无法回答" value="refused" />
            <el-option label="失败" value="failed" />
            <el-option label="处理中" value="running" />
            <el-option label="已取消" value="cancelled" />
          </el-select>
          <el-radio-group v-if="auth.isAdmin" v-model="scope" size="small" @change="() => load()">
            <el-radio-button value="self">我的</el-radio-button>
            <el-radio-button value="all">全站</el-radio-button>
          </el-radio-group>
        </div>
      </template>

      <el-table v-loading="loading" :data="runs" size="small" empty-text=" ">
        <el-table-column prop="id" label="#" width="70" />
        <el-table-column label="用户" width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <el-tooltip
              :content="row.user_email || row.user_name || `用户 #${row.user_id}`"
              placement="top"
            >
              <span>{{ row.user_name || row.user_email || `用户 #${row.user_id}` }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="功能" width="110">
          <template #default="{ row }">{{ AGENT_LABEL[row.agent_type] ?? row.agent_type }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="(statusType(row.status) as any)" effect="plain">
              {{ STATUS_TEXT[row.status] ?? row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="步骤" width="70">
          <template #default="{ row }">{{ row.trace_steps ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="参考" width="70">
          <template #default="{ row }">{{ row.citation_count ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="用量" width="120">
          <template #default="{ row }">
            {{ (row.prompt_tokens ?? 0) + (row.completion_tokens ?? 0) }}
          </template>
        </el-table-column>
        <el-table-column label="错误/原因" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ readable(row.error) || '—' }}</template>
        </el-table-column>
        <el-table-column label="开始时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="80">
          <template #default="{ row }">
            <el-button text size="small" @click="open(row)">详情</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState
            v-if="!loading"
            title="尚无运行记录"
            description="运行学习助手或生成学习资源后，这里会出现真实执行记录。"
            tone="empty"
          />
        </template>
      </el-table>
      <div v-if="runs.length && loaded === PAGE_SIZE" class="more">
        <el-button :loading="loading" @click="loadMore">加载更多</el-button>
      </div>
    </el-card>

    <el-drawer v-model="detailVisible" title="记录详情" size="46%">
      <template v-if="detail">
        <el-descriptions :column="2" border size="small" class="desc">
          <el-descriptions-item label="编号">{{ detail.id }}</el-descriptions-item>
          <el-descriptions-item label="用户">
            {{ detail.user_name || detail.user_email || `用户 #${detail.user_id}` }}
            <span v-if="detail.user_email && detail.user_email !== detail.user_name" class="mm-muted">
              （{{ detail.user_email }}）
            </span>
          </el-descriptions-item>
          <el-descriptions-item label="功能">{{ AGENT_LABEL[detail.agent_type] ?? detail.agent_type }}</el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag size="small" :type="(statusType(detail.status) as any)" effect="plain">
              {{ STATUS_TEXT[detail.status] ?? detail.status }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="输入用量">{{ detail.prompt_tokens }}</el-descriptions-item>
          <el-descriptions-item label="输出用量">{{ detail.completion_tokens }}</el-descriptions-item>
          <el-descriptions-item label="费用 (USD)">{{ detail.cost_usd }}</el-descriptions-item>
          <el-descriptions-item label="错误">{{ readable(detail.error) || '—' }}</el-descriptions-item>
        </el-descriptions>

        <!-- TracePanel 自带标题，外层不再重复 h4 -->
        <TracePanel class="trace-block" :events="(detail.trace ?? []) as TraceEvent[]" />

        <h4>输入</h4>
        <pre class="mm-mono json">{{ JSON.stringify(detail.input ?? {}, null, 2) }}</pre>

        <h4>输出</h4>
        <pre class="mm-mono json">{{ JSON.stringify(detail.output ?? {}, null, 2) }}</pre>

        <template v-if="detail.citations?.length">
          <!-- CitationList 自带标题与折叠，外层不再重复 h4 -->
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

.trace-block {
  margin-top: 14px;
}

.json {
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 10px;
  max-height: 260px;
  overflow: auto;
  white-space: pre-wrap;
}
</style>
