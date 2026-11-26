<script setup lang="ts">
/**
 * 系统管理：LLM 供应商（密钥只写不读）+ 用量统计 + 用户角色管理。
 */
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as admin from '@/api/admin'
import * as authApi from '@/api/auth'
import type { LLMProvider, User } from '@/api/types'

const providers = ref<LLMProvider[]>([])
const status = ref<Awaited<ReturnType<typeof admin.providerStatus>> | null>(null)
const usage = ref<admin.UsageReport | null>(null)
const users = ref<User[]>([])
const loading = ref(false)
const days = ref(30)

const dialog = ref(false)
const editingId = ref<number | null>(null)
const saving = ref(false)
const testing = ref<number | null>(null)

const form = reactive({
  name: '',
  base_url: '',
  api_key: '',
  model_fast: '',
  model_standard: '',
  model_pro: '',
  embedding_model: '',
  input_price_per_mtok: 0,
  output_price_per_mtok: 0,
  is_enabled: true,
  is_default: false,
})

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  try {
    const [list, state, report] = await Promise.all([
      admin.listProviders(),
      admin.providerStatus(),
      admin.usageReport(days.value),
    ])
    providers.value = list
    status.value = state
    usage.value = report
  } catch (error) {
    // 权限不足/令牌失效时不要抛未捕获的 Promise（控制台会刷一堆 AxiosError）
    ElMessage.error(error instanceof Error ? error.message : '管理数据加载失败')
  } finally {
    loading.value = false
  }
}

async function loadUsers(): Promise<void> {
  try {
    users.value = await authApi.listUsers()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '用户列表加载失败')
  }
}

function openCreate(): void {
  editingId.value = null
  Object.assign(form, {
    name: '',
    base_url: '',
    api_key: '',
    model_fast: '',
    model_standard: '',
    model_pro: '',
    embedding_model: '',
    input_price_per_mtok: 0,
    output_price_per_mtok: 0,
    is_enabled: true,
    is_default: false,
  })
  dialog.value = true
}

function openEdit(provider: LLMProvider): void {
  editingId.value = provider.id
  Object.assign(form, {
    name: provider.name,
    base_url: provider.base_url,
    api_key: '',
    model_fast: provider.model_fast,
    model_standard: provider.model_standard,
    model_pro: provider.model_pro,
    embedding_model: provider.embedding_model,
    input_price_per_mtok: provider.input_price_per_mtok,
    output_price_per_mtok: provider.output_price_per_mtok,
    is_enabled: provider.is_enabled,
    is_default: provider.is_default,
  })
  dialog.value = true
}

async function save(): Promise<void> {
  if (!form.name.trim() || !form.base_url.trim()) {
    ElMessage.warning('名称与 Base URL 必填')
    return
  }
  saving.value = true
  try {
    const payload = { ...form }
    if (editingId.value) {
      await admin.updateProvider(editingId.value, payload)
    } else {
      if (!payload.api_key.trim()) {
        ElMessage.warning('新建供应商必须填写 API Key')
        return
      }
      await admin.createProvider(payload)
    }
    ElMessage.success('已保存')
    dialog.value = false
    await load()
  } finally {
    saving.value = false
  }
}

async function test(provider: LLMProvider): Promise<void> {
  testing.value = provider.id
  try {
    const result = await admin.testProvider(provider.id)
    if (result.ok) {
      ElMessage.success('连通性正常')
    } else {
      ElMessage.error(`连通失败：${result.error ?? '未知错误'}`)
    }
    await load()
  } finally {
    testing.value = null
  }
}

async function remove(provider: LLMProvider): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除供应商「${provider.name}」？`, '确认删除', { type: 'warning' })
  } catch {
    return
  }
  await admin.deleteProvider(provider.id)
  ElMessage.success('已删除')
  await load()
}

async function changeRole(user: User, role: string): Promise<void> {
  await authApi.updateUser(user.id, { role })
  ElMessage.success('角色已更新')
  await loadUsers()
}

async function toggleActive(user: User): Promise<void> {
  await authApi.updateUser(user.id, { is_active: !user.is_active })
  ElMessage.success(user.is_active ? '已禁用' : '已启用')
  await loadUsers()
}

function cost(value: number): string {
  return `$${(value ?? 0).toFixed(4)}`
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <h2>系统管理</h2>
    </div>

    <el-alert
      :type="status?.configured ? 'success' : 'warning'"
      :closable="false"
      show-icon
      class="block"
      :title="
        status?.configured
          ? `当前生效：${status.name}（来源：${status.source === 'db' ? '数据库' : '环境变量'}）`
          : '未配置 LLM 供应商：生成类功能会走降级模板，问答会返回原文摘录'
      "
      :description="status?.configured ? status.base_url : status?.reason"
    />

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>LLM 供应商</span>
          <el-button size="small" type="primary" @click="openCreate">新增供应商</el-button>
        </div>
      </template>

      <el-table v-loading="loading" :data="providers" size="small">
        <el-table-column prop="name" label="名称" min-width="130" />
        <el-table-column prop="base_url" label="Base URL" min-width="200" show-overflow-tooltip />
        <el-table-column label="Key" width="120">
          <template #default="{ row }">
            <span class="mm-mono">{{ row.api_key_set ? row.api_key_masked : '未配置' }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="model_standard" label="标准模型" width="150" show-overflow-tooltip />
        <el-table-column label="状态" width="150">
          <template #default="{ row }">
            <el-tag v-if="row.is_default" size="small" type="success" effect="plain">默认</el-tag>
            <el-tag v-if="!row.is_enabled" size="small" type="info" effect="plain">停用</el-tag>
            <el-tag
              v-if="row.last_check_ok !== null"
              size="small"
              :type="row.last_check_ok ? 'success' : 'danger'"
              effect="plain"
            >
              {{ row.last_check_ok ? '连通' : '失败' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="200">
          <template #default="{ row }">
            <el-button text size="small" :loading="testing === row.id" @click="test(row)">测试</el-button>
            <el-button text size="small" @click="openEdit(row)">编辑</el-button>
            <el-button text size="small" type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!loading && !providers.length" description="还没有供应商" :image-size="60" />
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>用量统计</span>
          <el-select v-model="days" size="small" style="width: 120px" @change="load">
            <el-option label="近 7 天" :value="7" />
            <el-option label="近 30 天" :value="30" />
            <el-option label="近 90 天" :value="90" />
          </el-select>
        </div>
      </template>

      <div v-if="usage" class="usage-grid">
        <div class="usage-stat">
          <div class="usage-value">{{ usage.totals.calls }}</div>
          <div class="mm-muted">调用次数</div>
        </div>
        <div class="usage-stat">
          <div class="usage-value">{{ usage.totals.tokens }}</div>
          <div class="mm-muted">总 token</div>
        </div>
        <div class="usage-stat">
          <div class="usage-value">{{ cost(usage.totals.cost_usd) }}</div>
          <div class="mm-muted">总成本</div>
        </div>
      </div>

      <el-table v-if="usage?.by_model.length" :data="usage.by_model" size="small" class="mt12">
        <el-table-column prop="model" label="模型" min-width="180" />
        <el-table-column prop="calls" label="调用" width="80" />
        <el-table-column prop="prompt_tokens" label="Prompt" width="110" />
        <el-table-column prop="completion_tokens" label="Completion" width="120" />
        <el-table-column label="成本" width="110">
          <template #default="{ row }">{{ cost(row.cost_usd) }}</template>
        </el-table-column>
      </el-table>
      <el-empty v-else description="暂无用量记录" :image-size="60" />
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>用户管理</span>
          <el-button size="small" @click="loadUsers">加载用户</el-button>
        </div>
      </template>
      <el-table v-if="users.length" :data="users" size="small">
        <el-table-column prop="id" label="#" width="60" />
        <el-table-column prop="email" label="邮箱" min-width="200" />
        <el-table-column prop="username" label="昵称" width="140" />
        <el-table-column label="角色" width="150">
          <template #default="{ row }">
            <el-select :model-value="row.role" size="small" @change="(value: string) => changeRole(row, value)">
              <el-option label="学生" value="student" />
              <el-option label="教师" value="teacher" />
              <el-option label="管理员" value="admin" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.is_active ? 'success' : 'info'" effect="plain">
              {{ row.is_active ? '正常' : '禁用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-button text size="small" @click="toggleActive(row)">
              {{ row.is_active ? '禁用' : '启用' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <div v-else class="mm-muted empty">点击「加载用户」查看全部账号</div>
    </el-card>

    <el-dialog v-model="dialog" :title="editingId ? '编辑供应商' : '新增供应商'" width="640px">
      <el-form label-position="top">
        <div class="row2">
          <el-form-item label="名称" required>
            <el-input v-model="form.name" placeholder="例如：DeepSeek" />
          </el-form-item>
          <el-form-item label="Base URL" required>
            <el-input v-model="form.base_url" placeholder="https://api.deepseek.com/v1" />
          </el-form-item>
        </div>
        <el-form-item :label="editingId ? 'API Key（留空表示不修改）' : 'API Key'" :required="!editingId">
          <el-input v-model="form.api_key" type="password" show-password placeholder="sk-..." />
          <div class="mm-muted tip">密钥加密存储，接口只返回掩码，不会回显明文</div>
        </el-form-item>
        <div class="row3">
          <el-form-item label="快速模型">
            <el-input v-model="form.model_fast" />
          </el-form-item>
          <el-form-item label="标准模型">
            <el-input v-model="form.model_standard" />
          </el-form-item>
          <el-form-item label="高精度模型">
            <el-input v-model="form.model_pro" />
          </el-form-item>
        </div>
        <div class="row3">
          <el-form-item label="Embedding 模型（可选，用于向量重排）">
            <el-input v-model="form.embedding_model" />
          </el-form-item>
          <el-form-item label="输入价 / 百万 token">
            <el-input-number v-model="form.input_price_per_mtok" :min="0" :step="0.1" style="width: 100%" />
          </el-form-item>
          <el-form-item label="输出价 / 百万 token">
            <el-input-number v-model="form.output_price_per_mtok" :min="0" :step="0.1" style="width: 100%" />
          </el-form-item>
        </div>
        <div class="row2">
          <el-form-item label="启用">
            <el-switch v-model="form.is_enabled" />
          </el-form-item>
          <el-form-item label="设为默认">
            <el-switch v-model="form.is_default" />
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.usage-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
}

.usage-stat {
  background: #fafbfc;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 12px 14px;
}

.usage-value {
  font-size: 22px;
  font-weight: 600;
  color: var(--mm-primary);
}

.mt12 {
  margin-top: 12px;
}

.empty {
  font-size: 13px;
}

.row2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.row3 {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
}

.tip {
  font-size: 12px;
  margin-top: 2px;
}
</style>
