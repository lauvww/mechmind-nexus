<script setup lang="ts">
/**
 * 行政班与学期管理（管理员）。
 * 行政班只维护学生归属与历史；学期独立于课程，教学班在学期下关联课程与行政班。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/ui/PageHeader.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as api from '@/api/teaching'
import { formatDateTime } from '@/utils/format'
import {
  COHORT_MEMBER_STATUS_LABELS,
  COHORT_STATUS_LABELS,
  TERM_STATUS_LABELS,
  statusTagType,
} from '@/utils/teaching'
import type { Cohort, CohortMember, TeachingTerm, TeachingUser } from '@/api/teaching'

const route = useRoute()
const router = useRouter()
const TAB_NAMES = ['cohorts', 'terms'] as const
const initialTab = typeof route.query.tab === 'string' && TAB_NAMES.includes(route.query.tab as any)
  ? route.query.tab
  : 'cohorts'
const activeTab = ref(initialTab)

function onTabChange(raw: string | number): void {
  const tab = TAB_NAMES.includes(String(raw) as any) ? String(raw) : 'cohorts'
  activeTab.value = tab
  const query = { ...route.query }
  if (tab === 'cohorts') delete query.tab
  else query.tab = tab
  if (route.query.tab !== query.tab) void router.replace({ query })
}

// 学期
const terms = ref<TeachingTerm[]>([])
const termLoading = ref(false)
const termDialog = ref(false)
const termEditing = ref<TeachingTerm | null>(null)
const termForm = reactive({
  academic_year: '2026-2027',
  term_name: '',
  start_date: '',
  end_date: '',
  status: 'active',
})

// 行政班
const cohorts = ref<Cohort[]>([])
const cohortLoading = ref(false)
const cohortDialog = ref(false)
const cohortEditing = ref<Cohort | null>(null)
const cohortForm = reactive({
  name: '',
  cohort_code: '',
  major: '',
  grade: '',
  enrollment_year: 2026 as number | null,
})

const selectedCohort = ref<(Cohort & { members: CohortMember[] }) | null>(null)
const detailLoading = ref(false)
const addStudentVisible = ref(false)
const studentKeyword = ref('')
const studentCandidates = ref<TeachingUser[]>([])
const selectedStudentId = ref<number | null>(null)
const searching = ref(false)

const transferVisible = ref(false)
const transferMember = ref<CohortMember | null>(null)
const transferTargetId = ref<number | null>(null)

const activeMembers = computed(() =>
  (selectedCohort.value?.members ?? []).filter((row) => row.status === 'active'),
)
const historyMembers = computed(() =>
  (selectedCohort.value?.members ?? []).filter((row) => row.status !== 'active'),
)
const transferTargets = computed(() =>
  cohorts.value.filter((row) => row.status === 'active' && row.id !== selectedCohort.value?.id),
)

onMounted(async () => {
  await Promise.all([loadTerms(), loadCohorts()])
  if (cohorts.value.length) await selectCohort(cohorts.value[0].id)
})

// ---------------------------- 学期 ----------------------------

async function loadTerms(): Promise<void> {
  termLoading.value = true
  try {
    terms.value = await api.listTerms()
  } catch {
    terms.value = []
  } finally {
    termLoading.value = false
  }
}

function openTermDialog(term: TeachingTerm | null): void {
  termEditing.value = term
  if (term) {
    termForm.academic_year = term.academic_year
    termForm.term_name = term.term_name
    termForm.start_date = term.start_date ?? ''
    termForm.end_date = term.end_date ?? ''
    termForm.status = term.status
  } else {
    termForm.academic_year = '2026-2027'
    termForm.term_name = ''
    termForm.start_date = ''
    termForm.end_date = ''
    termForm.status = 'active'
  }
  termDialog.value = true
}

async function saveTerm(): Promise<void> {
  if (!termForm.academic_year.trim() || !termForm.term_name.trim()) {
    ElMessage.warning('请填写学年与学期名称')
    return
  }
  const payload = {
    academic_year: termForm.academic_year.trim(),
    term_name: termForm.term_name.trim(),
    start_date: termForm.start_date || null,
    end_date: termForm.end_date || null,
    status: termForm.status,
  }
  if (termEditing.value) {
    await api.updateTerm(termEditing.value.id, payload)
    ElMessage.success('学期已更新')
  } else {
    await api.createTerm(payload)
    ElMessage.success('学期已创建')
  }
  termDialog.value = false
  await loadTerms()
}

async function changeTermStatus(term: TeachingTerm, status: string): Promise<void> {
  await api.updateTerm(term.id, { status })
  ElMessage.success(`学期已设为「${TERM_STATUS_LABELS[status] ?? status}」`)
  await loadTerms()
}

// ---------------------------- 行政班 ----------------------------

async function loadCohorts(): Promise<void> {
  cohortLoading.value = true
  try {
    cohorts.value = await api.listCohorts()
  } catch {
    cohorts.value = []
  } finally {
    cohortLoading.value = false
  }
}

function openCohortDialog(cohort: Cohort | null): void {
  cohortEditing.value = cohort
  if (cohort) {
    cohortForm.name = cohort.name
    cohortForm.cohort_code = cohort.cohort_code
    cohortForm.major = cohort.major
    cohortForm.grade = cohort.grade
    cohortForm.enrollment_year = cohort.enrollment_year
  } else {
    cohortForm.name = ''
    cohortForm.cohort_code = ''
    cohortForm.major = ''
    cohortForm.grade = ''
    cohortForm.enrollment_year = 2026
  }
  cohortDialog.value = true
}

async function saveCohort(): Promise<void> {
  if (!cohortForm.name.trim() || !cohortForm.cohort_code.trim()) {
    ElMessage.warning('请填写行政班名称与编码')
    return
  }
  const payload = {
    name: cohortForm.name.trim(),
    cohort_code: cohortForm.cohort_code.trim(),
    major: cohortForm.major.trim(),
    grade: cohortForm.grade.trim(),
    enrollment_year: cohortForm.enrollment_year,
  }
  if (cohortEditing.value) {
    await api.updateCohort(cohortEditing.value.id, payload)
    ElMessage.success('行政班已更新')
  } else {
    const created = await api.createCohort(payload)
    ElMessage.success('行政班已创建')
    await loadCohorts()
    await selectCohort(created.id)
  }
  cohortDialog.value = false
  await loadCohorts()
  if (selectedCohort.value) await selectCohort(selectedCohort.value.id)
}

async function selectCohort(cohortId: number): Promise<void> {
  detailLoading.value = true
  try {
    selectedCohort.value = await api.getCohort(cohortId)
  } catch {
    selectedCohort.value = null
  } finally {
    detailLoading.value = false
  }
}

async function archiveCohort(cohort: Cohort): Promise<void> {
  await ElMessageBox.confirm(
    `归档「${cohort.name}」后，在班学生记录会标记为已毕业并保留历史。`,
    '归档行政班',
    { type: 'warning' },
  )
  await api.archiveCohort(cohort.id)
  ElMessage.success('行政班已归档')
  await loadCohorts()
  await selectCohort(cohort.id)
}

async function searchStudents(): Promise<void> {
  searching.value = true
  try {
    studentCandidates.value = await api.searchTeachingUsers({
      role: 'student',
      query: studentKeyword.value.trim(),
      limit: 30,
    })
  } catch {
    studentCandidates.value = []
  } finally {
    searching.value = false
  }
}

function openAddStudent(): void {
  studentKeyword.value = ''
  studentCandidates.value = []
  selectedStudentId.value = null
  addStudentVisible.value = true
  void searchStudents()
}

async function confirmAddStudent(): Promise<void> {
  if (!selectedCohort.value || !selectedStudentId.value) {
    ElMessage.warning('请选择学生')
    return
  }
  try {
    await api.addCohortMember(selectedCohort.value.id, { student_id: selectedStudentId.value })
    ElMessage.success('学生已加入行政班')
    addStudentVisible.value = false
    await Promise.all([selectCohort(selectedCohort.value.id), loadCohorts()])
  } catch {
    // 已提示
  }
}

async function removeMember(member: CohortMember): Promise<void> {
  if (!selectedCohort.value) return
  await ElMessageBox.confirm(
    `将 ${member.username || member.email} 移出行政班？历史记录会保留。`,
    '移除学生',
    { type: 'warning' },
  )
  await api.removeCohortMember(selectedCohort.value.id, member.user_id)
  ElMessage.success('已移出行政班')
  await Promise.all([selectCohort(selectedCohort.value.id), loadCohorts()])
}

function openTransfer(member: CohortMember): void {
  transferMember.value = member
  transferTargetId.value = null
  transferVisible.value = true
}

async function confirmTransfer(): Promise<void> {
  if (!selectedCohort.value || !transferMember.value || !transferTargetId.value) {
    ElMessage.warning('请选择目标行政班')
    return
  }
  await api.transferCohortMember(
    selectedCohort.value.id,
    transferMember.value.user_id,
    transferTargetId.value,
  )
  ElMessage.success('转班成功，原行政班历史记录已保留')
  transferVisible.value = false
  await Promise.all([selectCohort(selectedCohort.value.id), loadCohorts()])
}
</script>

<template>
  <div class="mm-page">
    <PageHeader
      eyebrow="系统管理"
      title="行政班与学期"
      subtitle="维护学生行政班与学期时间维度；教学班从行政班同步成员，历史归属可追溯。"
    />

    <el-tabs v-model="activeTab" @tab-change="onTabChange">
      <el-tab-pane label="行政班管理" name="cohorts">
        <el-row :gutter="16">
          <el-col :xs="24" :lg="9">
            <el-card shadow="never" class="block">
              <template #header>
                <div class="card-head">
                  <span>行政班列表</span>
                  <el-button type="primary" size="small" @click="openCohortDialog(null)">新建行政班</el-button>
                </div>
              </template>
              <div v-loading="cohortLoading">
                <p v-if="!cohorts.length && !cohortLoading" class="inline-empty">还没有行政班，点击右上角「新建行政班」开始。</p>
                <div
                  v-for="cohort in cohorts"
                  :key="cohort.id"
                  class="cohort-card"
                  :class="{ active: selectedCohort?.id === cohort.id }"
                  @click="selectCohort(cohort.id)"
                >
                  <div class="cohort-main">
                    <div>
                      <div class="cohort-name">{{ cohort.name }}</div>
                      <div class="mm-muted small">
                        {{ cohort.cohort_code }} · {{ cohort.major || '未填专业' }} · {{ cohort.grade || '未填年级' }}
                      </div>
                    </div>
                    <el-tag size="small" :type="statusTagType(cohort.status)" effect="plain">
                      {{ COHORT_STATUS_LABELS[cohort.status] ?? cohort.status }}
                    </el-tag>
                  </div>
                  <div class="mm-muted small">在班 {{ cohort.member_count }} 人 · 入学 {{ cohort.enrollment_year ?? '—' }}</div>
                </div>
              </div>
            </el-card>
          </el-col>

          <el-col :xs="24" :lg="15">
            <el-card v-if="selectedCohort" shadow="never" class="block">
              <template #header>
                <div class="card-head">
                  <div>
                    <b>{{ selectedCohort.name }}</b>
                    <span class="mm-muted small">（{{ selectedCohort.cohort_code }}）</span>
                    <el-tag size="small" :type="statusTagType(selectedCohort.status)" effect="plain" class="ml8">
                      {{ COHORT_STATUS_LABELS[selectedCohort.status] ?? selectedCohort.status }}
                    </el-tag>
                  </div>
                  <div class="head-actions">
                    <el-button size="small" @click="openCohortDialog(selectedCohort)">编辑</el-button>
                    <el-button
                      v-if="selectedCohort.status === 'active'"
                      size="small"
                      type="primary"
                      @click="openAddStudent"
                    >
                      添加学生
                    </el-button>
                    <el-button
                      v-if="selectedCohort.status === 'active'"
                      size="small"
                      type="danger"
                      plain
                      @click="archiveCohort(selectedCohort)"
                    >
                      归档
                    </el-button>
                  </div>
                </div>
              </template>

              <div v-loading="detailLoading">
                <div class="info-line mm-muted">
                  专业：{{ selectedCohort.major || '—' }} · 年级：{{ selectedCohort.grade || '—' }} ·
                  入学年份：{{ selectedCohort.enrollment_year ?? '—' }}
                </div>
                <div class="sub-title">在班学生（{{ activeMembers.length }}）</div>
                <el-table :data="activeMembers" size="small" empty-text="暂无在班学生">
                  <el-table-column label="学生" min-width="170">
                    <template #default="{ row }">
                      <div>{{ row.username || '未设置姓名' }}</div>
                      <div class="mm-muted small">{{ row.email }}</div>
                    </template>
                  </el-table-column>
                  <el-table-column label="加入时间" width="170">
                    <template #default="{ row }">{{ formatDateTime(row.joined_at) }}</template>
                  </el-table-column>
                  <el-table-column label="操作" width="180">
                    <template #default="{ row }">
                      <el-button
                        v-if="selectedCohort.status === 'active'"
                        text
                        size="small"
                        type="primary"
                        @click="openTransfer(row)"
                      >
                        转班
                      </el-button>
                      <el-button
                        v-if="selectedCohort.status === 'active'"
                        text
                        size="small"
                        type="danger"
                        @click="removeMember(row)"
                      >
                        移出
                      </el-button>
                    </template>
                  </el-table-column>
                </el-table>

                <template v-if="historyMembers.length">
                  <div class="sub-title">历史成员记录（{{ historyMembers.length }}）</div>
                  <el-table :data="historyMembers" size="small">
                    <el-table-column label="学生" min-width="170">
                      <template #default="{ row }">
                        <div>{{ row.username || '未设置姓名' }}</div>
                        <div class="mm-muted small">{{ row.email }}</div>
                      </template>
                    </el-table-column>
                    <el-table-column label="状态" width="100">
                      <template #default="{ row }">
                        <el-tag size="small" type="info" effect="plain">
                          {{ COHORT_MEMBER_STATUS_LABELS[row.status] ?? row.status }}
                        </el-tag>
                      </template>
                    </el-table-column>
                    <el-table-column label="加入时间" width="170">
                      <template #default="{ row }">{{ formatDateTime(row.joined_at) }}</template>
                    </el-table-column>
                    <el-table-column label="离开时间" width="170">
                      <template #default="{ row }">{{ formatDateTime(row.left_at) }}</template>
                    </el-table-column>
                  </el-table>
                </template>
              </div>
            </el-card>
            <p v-else class="inline-empty">从左侧选择一个行政班查看成员，或先新建行政班。</p>
          </el-col>
        </el-row>
      </el-tab-pane>

      <el-tab-pane label="学期管理" name="terms">
        <el-card shadow="never" class="block">
          <div class="card-head">
            <span class="mm-muted">学期归档保留历史教学班与学习记录；“已完成/已归档”学期不能新建教学班</span>
            <el-button type="primary" size="small" @click="openTermDialog(null)">新建学期</el-button>
          </div>
          <el-table v-loading="termLoading" :data="terms" size="small" empty-text="还没有学期">
            <el-table-column label="学年学期" min-width="200">
              <template #default="{ row }">
                <b>{{ row.academic_year }} {{ row.term_name }}</b>
              </template>
            </el-table-column>
            <el-table-column label="起止日期" min-width="200">
              <template #default="{ row }">{{ row.start_date || '—' }} ~ {{ row.end_date || '—' }}</template>
            </el-table-column>
            <el-table-column label="状态" width="100">
              <template #default="{ row }">
                <el-tag size="small" :type="statusTagType(row.status)" effect="plain">
                  {{ TERM_STATUS_LABELS[row.status] ?? row.status }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="创建时间" width="170">
              <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column label="操作" width="300">
              <template #default="{ row }">
                <el-button text size="small" type="primary" @click="openTermDialog(row)">编辑</el-button>
                <el-button v-if="row.status !== 'active'" text size="small" @click="changeTermStatus(row, 'active')">
                  设为当前
                </el-button>
                <el-button v-if="row.status !== 'completed'" text size="small" @click="changeTermStatus(row, 'completed')">
                  标记完成
                </el-button>
                <el-button v-if="row.status !== 'archived'" text size="small" type="danger" @click="changeTermStatus(row, 'archived')">
                  归档
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <!-- 新建/编辑行政班 -->
    <el-dialog v-model="cohortDialog" :title="cohortEditing ? '编辑行政班' : '新建行政班'" width="520px">
      <el-form label-width="96px">
        <el-form-item label="行政班名称" required>
          <el-input v-model="cohortForm.name" maxlength="200" placeholder="例如 2026级机械设计制造及其自动化1班" />
        </el-form-item>
        <el-form-item label="班级编码" required>
          <el-input v-model="cohortForm.cohort_code" maxlength="64" placeholder="例如 JX2601" />
        </el-form-item>
        <el-form-item label="专业">
          <el-input v-model="cohortForm.major" maxlength="120" />
        </el-form-item>
        <el-form-item label="年级">
          <el-input v-model="cohortForm.grade" maxlength="32" placeholder="例如 2026级" />
        </el-form-item>
        <el-form-item label="入学年份">
          <el-input-number v-model="cohortForm.enrollment_year" :min="1900" :max="2200" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="cohortDialog = false">取消</el-button>
        <el-button type="primary" @click="saveCohort">保存</el-button>
      </template>
    </el-dialog>

    <!-- 添加学生 -->
    <el-dialog v-model="addStudentVisible" title="添加学生到行政班" width="520px">
      <div class="dialog-search">
        <el-input v-model="studentKeyword" placeholder="按姓名/邮箱/ID 搜索学生" clearable @keyup.enter="searchStudents" />
        <el-button :loading="searching" @click="searchStudents">搜索</el-button>
      </div>
      <el-select v-model="selectedStudentId" filterable placeholder="选择学生" style="width: 100%; margin-top: 12px">
        <el-option
          v-for="user in studentCandidates"
          :key="user.id"
          :label="`${user.username || '未设置姓名'}（${user.email}）`"
          :value="user.id"
        />
      </el-select>
      <p class="mm-muted small" style="margin-top: 10px">
        同一学生同一时间只能属于一个有效行政班；如学生已有班级，请使用「转班」保留历史。
      </p>
      <template #footer>
        <el-button @click="addStudentVisible = false">取消</el-button>
        <el-button type="primary" @click="confirmAddStudent">添加</el-button>
      </template>
    </el-dialog>

    <!-- 转班 -->
    <el-dialog v-model="transferVisible" title="学生转班" width="460px">
      <p class="mm-muted">
        将 {{ transferMember?.username || transferMember?.email }} 转入目标行政班，原行政班记录保留为「已转班」。
      </p>
      <el-select v-model="transferTargetId" filterable placeholder="选择目标行政班" style="width: 100%">
        <el-option
          v-for="cohort in transferTargets"
          :key="cohort.id"
          :label="`${cohort.name}（${cohort.cohort_code}）`"
          :value="cohort.id"
        />
      </el-select>
      <template #footer>
        <el-button @click="transferVisible = false">取消</el-button>
        <el-button type="primary" @click="confirmTransfer">确认转班</el-button>
      </template>
    </el-dialog>

    <!-- 新建/编辑学期 -->
    <el-dialog v-model="termDialog" :title="termEditing ? '编辑学期' : '新建学期'" width="520px">
      <el-form label-width="96px">
        <el-form-item label="学年" required>
          <el-input v-model="termForm.academic_year" maxlength="32" placeholder="例如 2026-2027" />
        </el-form-item>
        <el-form-item label="学期名称" required>
          <el-input v-model="termForm.term_name" maxlength="64" placeholder="例如 第一学期" />
        </el-form-item>
        <el-form-item label="开始日期">
          <el-date-picker v-model="termForm.start_date" type="date" value-format="YYYY-MM-DD" />
        </el-form-item>
        <el-form-item label="结束日期">
          <el-date-picker v-model="termForm.end_date" type="date" value-format="YYYY-MM-DD" />
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="termForm.status" style="width: 100%">
            <el-option label="未开始" value="draft" />
            <el-option label="当前学期" value="active" />
            <el-option label="已完成" value="completed" />
            <el-option label="已归档" value="archived" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="termDialog = false">取消</el-button>
        <el-button type="primary" @click="saveTerm">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.inline-empty {
  margin: 18px 8px;
  text-align: center;
  color: var(--mm-text-muted);
  font-size: 13px;
  line-height: 1.7;
}
.title-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.sub-inline {
  font-size: 12.5px;
}
.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.head-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.cohort-card {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
  cursor: pointer;
  transition: 0.15s;
}
.cohort-card:hover,
.cohort-card.active {
  border-color: var(--mm-primary);
  background: var(--mm-surface-subtle);
}
.cohort-main {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  align-items: flex-start;
  margin-bottom: 4px;
}
.cohort-name {
  font-weight: 600;
}
.small {
  font-size: 12px;
}
.ml8 {
  margin-left: 8px;
}
.info-line {
  font-size: 12.5px;
  margin-bottom: 10px;
}
.sub-title {
  font-weight: 600;
  font-size: 13px;
  margin: 16px 0 8px;
}
.dialog-search {
  display: flex;
  gap: 8px;
}
</style>
