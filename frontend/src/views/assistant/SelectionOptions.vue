<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { summary, type Conditions } from './planSummary'
import Icon from '../../components/Icon.vue'

export type SelectionOption = {id:string; label:string; applied?:Conditions; ranking_note?:string; kept?:string[]; changes?:{field:string; label:string}[]}
const props = defineProps<{ options:SelectionOption[]; active:boolean; deadline?:number; busy:boolean }>()
const emit = defineEmits<{ choose:[option:SelectionOption] }>()
const expired = ref(false)
const available = computed(() => props.active && !expired.value)
const count = computed(() => props.options[0].changes?.length || 1)

// 页面休眠可能推迟定时器。点击时再检查一次，最终以服务端校验为准。
watch(() => [props.active, props.deadline], (_, __, cleanup) => {
  const left = (props.deadline ?? 0) - performance.now()
  expired.value = left <= 0
  if (!props.active || expired.value) return
  const timer = setTimeout(() => { expired.value = true }, left)
  cleanup(() => clearTimeout(timer))
}, { immediate:true })

function choose(option:SelectionOption) {
  if (performance.now() >= (props.deadline ?? 0)) expired.value = true
  if (available.value && !props.busy) emit('choose', option)
}
</script>

<template>
  <div class="adjustments">
    <small v-if="options[0].applied && summary(options[0].applied)">{{ available ? '当前筛选' : '当时筛选' }} · {{ summary(options[0].applied) }}</small>
    <strong v-if="!available">上次筛选的参考值</strong>
    <strong v-else-if="options[0].ranking_note">{{ options[0].ranking_note }}</strong>
    <strong v-else-if="count>1">至少同时调整 {{ count }} 项，选一套重新筛选</strong>
    <strong v-else>只改一项，重新筛选</strong>
    <button v-for="option in options" :key="option.id" :disabled="busy || !available" @click="choose(option)">
      <span v-if="option.changes?.length" class="changes">
        <span v-if="option.kept?.length" class="kept">保留 {{ option.kept.join(' · ') }}</span>
        <span v-for="change in option.changes" :key="change.field">{{ change.label }}</span>
      </span>
      <span v-else>{{ option.label }}</span>
      <Icon v-if="available" name="next"/>
    </button>
    <small v-if="available && !options[0].ranking_note && options.length>1">也可以告诉我想优先保留哪项条件。</small>
    <small v-if="available">方案自生成起 10 分钟内有效。点击后重新核价，不会下单。</small>
    <small v-else-if="active">方案已过期。可以告诉我「按刚才的条件重新筛选」。</small>
    <small v-else>当前对话已更新，这组选项已失效。</small>
  </div>
</template>

<style scoped>
.adjustments{display:grid;gap:8px;margin-top:14px;padding-top:12px;border-top:1px solid #e4e9f3;white-space:normal}
.adjustments strong{font-size:14px}
.adjustments .kept{font-weight:600;color:#21314b;font-size:13px;margin-bottom:2px}
.adjustments .changes{display:grid;gap:5px;font-variant-numeric:tabular-nums;line-height:1.45}
.adjustments button{display:flex;align-items:center;justify-content:space-between;gap:4px;text-align:left;font-size:14px;font-weight:550;border:1px solid #d4dffe;color:#214ac8;background:#f6f8ff;border-radius:10px;padding:11px 12px}
.adjustments button:enabled:hover{border-color:#2455e5;background:#edf2ff}
.adjustments button:disabled{filter:grayscale(1);opacity:.7}
.adjustments small{color:#656f84;font-size:12px;line-height:1.6}
</style>
