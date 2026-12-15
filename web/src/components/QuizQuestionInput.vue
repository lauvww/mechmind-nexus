<script setup lang="ts">
/**
 * 单题作答输入组件：练习测评、教学班测验任务与错题重新练习共用同一套答题控件。
 * 支持单选 / 多选 / 判断 / 简答；答案值统一为字符串（多选用逗号分隔选项字母）。
 */
import { computed } from 'vue'

export interface QuizQuestionLike {
  id: number
  question_type: string
  stem: string
  options?: string[]
}

const props = withDefaults(
  defineProps<{
    item: QuizQuestionLike
    index: number
    modelValue: string
    disabled?: boolean
  }>(),
  { disabled: false },
)

const emit = defineEmits<{
  (event: 'update:modelValue', value: string): void
}>()

const TYPE_LABELS: Record<string, string> = {
  single_choice: '单选',
  multi_choice: '多选',
  true_false: '判断',
  short_answer: '简答',
}

const typeLabel = computed(() => TYPE_LABELS[props.item.question_type] ?? props.item.question_type)
const options = computed(() => props.item.options ?? [])

function optionLetter(index: number): string {
  return String.fromCharCode(65 + index)
}

const multiSelected = computed(() =>
  (props.modelValue ?? '').split(',').filter(Boolean),
)

function toggleMulti(value: string): void {
  if (props.disabled) return
  const current = multiSelected.value
  const next = current.includes(value)
    ? current.filter((entry) => entry !== value)
    : [...current, value]
  emit('update:modelValue', next.join(','))
}
</script>

<template>
  <div class="question">
    <div class="stem">
      <span class="num">{{ index + 1 }}.</span>
      <span>{{ item.stem }}</span>
      <el-tag size="small" effect="plain" class="type-tag">{{ typeLabel }}</el-tag>
    </div>

    <el-radio-group
      v-if="item.question_type === 'single_choice' || item.question_type === 'true_false'"
      :model-value="modelValue"
      :disabled="disabled"
      class="options"
      @update:model-value="emit('update:modelValue', String($event ?? ''))"
    >
      <el-radio
        v-for="(option, optIndex) in item.question_type === 'true_false' ? ['true', 'false'] : options"
        :key="optIndex"
        :value="item.question_type === 'true_false' ? option : optionLetter(optIndex)"
      >
        {{
          item.question_type === 'true_false'
            ? option === 'true'
              ? '正确'
              : '错误'
            : `${optionLetter(optIndex)}. ${option}`
        }}
      </el-radio>
    </el-radio-group>

    <div v-else-if="item.question_type === 'multi_choice'" class="options">
      <el-checkbox
        v-for="(option, optIndex) in options"
        :key="optIndex"
        :model-value="multiSelected.includes(optionLetter(optIndex))"
        :disabled="disabled"
        @change="toggleMulti(optionLetter(optIndex))"
      >
        {{ optionLetter(optIndex) }}. {{ option }}
      </el-checkbox>
    </div>

    <el-input
      v-else
      :model-value="modelValue"
      :disabled="disabled"
      type="textarea"
      :rows="3"
      placeholder="请分点作答"
      @update:model-value="emit('update:modelValue', String($event ?? ''))"
    />
  </div>
</template>

<style scoped>
.question {
  padding: 14px 0;
  border-bottom: 1px dashed var(--mm-border);
}

.stem {
  display: flex;
  gap: 6px;
  align-items: baseline;
  font-weight: 500;
}

.num {
  color: var(--mm-primary);
  font-weight: 600;
}

.type-tag {
  margin-left: auto;
  flex: 0 0 auto;
}

.options {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 10px;
  padding-left: 20px;
  align-items: flex-start;
}
</style>
