<script setup lang="ts">
/**
 * 测验资源卡片：可交互答题（单选/多选/判断/简答），有答案时提供「显示答案/解析」。
 *
 * 学生端拿到的 `answer` / `explanation` 可能被后端置空，此时只渲染答题卡，
 * 不显示"答案缺失"这种吓人的提示。
 */
import { computed, reactive, ref } from 'vue'
import MarkdownView from '@/components/MarkdownView.vue'
import { normalizeQuiz, type QuizQuestionContent } from '@/utils/resourceContent'

const props = defineProps<{ content: Record<string, unknown> }>()

const quiz = computed(() => normalizeQuiz(props.content))
const answers = reactive<Record<number, string | string[]>>({})
const revealed = ref(false)

const DIFFICULTY_LABEL: Record<string, string> = { easy: '入门', medium: '进阶', hard: '挑战' }
const TYPE_LABEL: Record<string, string> = {
  single_choice: '单选',
  multi_choice: '多选',
  true_false: '判断',
  short_answer: '简答',
}

const hasAnyAnswer = computed(() => quiz.value.questions.some((question) => question.answer))
const difficultyCount = computed(() => {
  const tally: Record<string, number> = {}
  for (const question of quiz.value.questions) {
    const key = question.difficulty || 'medium'
    tally[key] = (tally[key] ?? 0) + 1
  }
  return Object.entries(tally)
})

function optionLetter(index: number): string {
  return String.fromCharCode(65 + index)
}

/** 选项文本本身可能已带 "A. " 前缀，避免出现 "A. A. ..."。 */
function optionText(option: string, index: number): string {
  return /^[A-Ha-h][.、．)）]\s*/.test(option) ? option : `${optionLetter(index)}. ${option}`
}

function isMultiChecked(questionIndex: number, letter: string): boolean {
  const value = answers[questionIndex]
  return Array.isArray(value) && value.includes(letter)
}

function toggleMulti(questionIndex: number, letter: string, checked: boolean): void {
  const current = Array.isArray(answers[questionIndex]) ? [...(answers[questionIndex] as string[])] : []
  const next = checked ? [...current, letter] : current.filter((item) => item !== letter)
  answers[questionIndex] = next.sort()
}

function shortText(questionIndex: number): string {
  const value = answers[questionIndex]
  return typeof value === 'string' ? value : ''
}

function setShortText(questionIndex: number, value: string): void {
  answers[questionIndex] = value
}

/** 把答案拆成可比较的片段：支持 "A" / "A、C" / "A,C" / 选项原文 / 判断 "true"。 */
function answerPieces(question: QuizQuestionContent): string[] {
  return question.answer
    .split(/[,，、;；\s]+/)
    .map((piece) => piece.trim().toLowerCase())
    .filter(Boolean)
}

function isOptionCorrect(question: QuizQuestionContent, index: number): boolean {
  const pieces = answerPieces(question)
  if (!pieces.length) return false
  const letter = optionLetter(index).toLowerCase()
  const text = question.options[index]?.trim().toLowerCase() ?? ''
  const textWithoutPrefix = text.replace(/^[a-h][.、．)）]\s*/, '')
  return pieces.some((piece) => piece === letter || piece === text || piece === textWithoutPrefix)
}

function answerText(question: QuizQuestionContent): string {
  if (!question.answer) return ''
  if (question.question_type === 'true_false') {
    const value = question.answer.trim().toLowerCase()
    if (['true', 't', '1', '对', '正确', '是'].includes(value)) return '正确'
    if (['false', 'f', '0', '错', '错误', '否'].includes(value)) return '错误'
  }
  return question.answer
}

function answeredCount(): number {
  return quiz.value.questions.filter((_, index) => {
    const value = answers[index]
    return Array.isArray(value) ? value.length > 0 : Boolean(value && String(value).trim())
  }).length
}
</script>

<template>
  <div class="quiz-resource">
    <div class="quiz-bar">
      <div class="quiz-stats">
        <span class="stat-strong">{{ quiz.questions.length }}</span>
        <span class="mm-muted">题</span>
        <el-divider direction="vertical" />
        <span class="mm-muted">已作答</span>
        <span class="stat-strong">{{ answeredCount() }}</span>
        <el-divider direction="vertical" />
        <el-tag
          v-for="[level, count] in difficultyCount"
          :key="level"
          size="small"
          effect="plain"
          :type="level === 'hard' ? 'danger' : level === 'easy' ? 'success' : 'warning'"
        >
          {{ DIFFICULTY_LABEL[level] ?? level }} × {{ count }}
        </el-tag>
      </div>
      <el-button v-if="hasAnyAnswer" size="small" :type="revealed ? 'info' : 'primary'" plain @click="revealed = !revealed">
        {{ revealed ? '隐藏答案与解析' : '显示答案与解析' }}
      </el-button>
    </div>

    <el-alert
      v-if="quiz.instructions"
      type="info"
      :closable="false"
      show-icon
      :title="quiz.instructions"
      class="instructions"
    />

    <div v-for="(question, index) in quiz.questions" :key="index" class="question">
      <div class="stem">
        <span class="num">{{ index + 1 }}</span>
        <div class="stem-text">
          <MarkdownView :content="question.stem" compact />
        </div>
        <div class="tags">
          <el-tag size="small" effect="plain">{{ TYPE_LABEL[question.question_type] }}</el-tag>
          <el-tag
            size="small"
            effect="plain"
            :type="question.difficulty === 'hard' ? 'danger' : question.difficulty === 'easy' ? 'success' : 'warning'"
          >
            {{ DIFFICULTY_LABEL[question.difficulty] ?? question.difficulty }}
          </el-tag>
        </div>
      </div>

      <el-radio-group
        v-if="question.question_type === 'single_choice'"
        v-model="answers[index]"
        class="options"
      >
        <el-radio
          v-for="(option, optIndex) in question.options"
          :key="optIndex"
          :value="optionLetter(optIndex)"
          class="option"
          :class="{ correct: revealed && isOptionCorrect(question, optIndex) }"
        >
          {{ optionText(option, optIndex) }}
        </el-radio>
      </el-radio-group>

      <el-radio-group
        v-else-if="question.question_type === 'true_false'"
        v-model="answers[index]"
        class="options"
      >
        <el-radio value="true" class="option" :class="{ correct: revealed && isOptionCorrect(question, 0) }">正确</el-radio>
        <el-radio value="false" class="option" :class="{ correct: revealed && isOptionCorrect(question, 1) }">错误</el-radio>
      </el-radio-group>

      <div v-else-if="question.question_type === 'multi_choice'" class="options">
        <el-checkbox
          v-for="(option, optIndex) in question.options"
          :key="optIndex"
          :model-value="isMultiChecked(index, optionLetter(optIndex))"
          class="option"
          :class="{ correct: revealed && isOptionCorrect(question, optIndex) }"
          @change="(checked: boolean | string | number) => toggleMulti(index, optionLetter(optIndex), Boolean(checked))"
        >
          {{ optionText(option, optIndex) }}
        </el-checkbox>
      </div>

      <el-input
        v-else
        :model-value="shortText(index)"
        type="textarea"
        :rows="3"
        placeholder="写下你的答案…"
        @update:model-value="(value: string) => setShortText(index, value)"
      />

      <div v-if="revealed && hasAnyAnswer" class="answer-panel">
        <template v-if="question.answer">
          <div class="answer-head">
            <el-icon><CircleCheck /></el-icon>
            <span>参考答案</span>
            <span v-if="question.question_type !== 'short_answer'" class="answer-key">{{ answerText(question) }}</span>
          </div>
          <MarkdownView v-if="question.question_type === 'short_answer'" :content="question.answer" compact />
        </template>
        <div v-if="question.explanation" class="explanation">
          <div class="explanation-label">解析</div>
          <MarkdownView :content="question.explanation" compact />
        </div>
        <div v-if="question.rubric.length" class="rubric">
          <span class="mm-muted">评分要点：</span>
          <el-tag v-for="(point, rubricIndex) in question.rubric" :key="rubricIndex" size="small" effect="plain">
            {{ point }}
          </el-tag>
        </div>
      </div>
    </div>

    <el-empty v-if="!quiz.questions.length" description="测验没有题目" :image-size="60" />
  </div>
</template>

<style scoped>
.quiz-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 12px;
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  margin-bottom: 12px;
}

.quiz-stats {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}

.stat-strong {
  font-size: 18px;
  font-weight: 600;
  color: var(--mm-primary);
}

.instructions {
  margin-bottom: 14px;
}

.question {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 12px 14px;
  margin-bottom: 12px;
  background: var(--mm-surface);
}

.stem {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 10px;
}

.num {
  flex: 0 0 24px;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: var(--mm-primary);
  color: var(--mm-surface);
  font-size: 12px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-top: 2px;
}

.stem-text {
  flex: 1;
  min-width: 0;
}

.tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  flex: 0 0 auto;
}

.options {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding-left: 34px;
}

.option {
  height: auto;
  padding: 6px 10px;
  margin-right: 0;
  border-radius: 6px;
  white-space: normal;
  line-height: 1.6;
}

.option.correct {
  background: var(--mm-success-bg);
  color: var(--mm-success);
  font-weight: 500;
}

.answer-panel {
  margin-top: 12px;
  margin-left: 34px;
  border-left: 3px solid var(--mm-success);
  background: var(--mm-success-bg);
  border-radius: 0 8px 8px 0;
  padding: 10px 12px;
}

.answer-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  color: var(--mm-success);
  font-size: 13px;
  margin-bottom: 4px;
}

.answer-key {
  font-family: 'JetBrains Mono', monospace;
  background: var(--mm-success-bg);
  border-radius: 4px;
  padding: 1px 8px;
}

.explanation {
  margin-top: 8px;
}

.explanation-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--mm-muted);
  margin-bottom: 2px;
}

.rubric {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
  font-size: 12px;
}
</style>
