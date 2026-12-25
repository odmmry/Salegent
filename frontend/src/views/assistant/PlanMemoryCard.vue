<script setup lang="ts">
// 卡片只提交所见版本和快照编号，条件本身由服务端从本人会话读取。
import { ref } from 'vue'
import { summary, type MemoryCard, type Conditions } from './planSummary'

const props = defineProps<{card:MemoryCard; current?:{snapshot:string;conditions:Conditions}
  continuation?:string; active:boolean; disabled:boolean}>()
const emit = defineEmits<{restore:[version:string]; changed:[deleted:boolean]}>()
const busy = ref(false)
const done = ref(false)
const note = ref('')
const fields:Record<string,string> = {brand:'品牌',preferences:'排序偏好',filters:'商品属性',priority:'取舍偏好',budget_yuan:'预算',category:'品类',excluded_skus:'排除原购配置',
  software:'软件',also_required:'其他软件'}
function labels(keys?:string[]) {
  return keys?.map(k=>fields[k]||k).join('、')
}
async function confirm() {
  const deleting = props.card.operation==='forget'
  if (busy.value || done.value || props.disabled || !props.active || (!deleting && !props.current)) return
  busy.value=true
  try {
    const res = await fetch('/api/user/agent/plan',{method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({operation:deleting?'delete':'save',version:props.card.version,
        continuation:props.continuation,snapshot:props.current?.snapshot})})
    if (res.status===409) {
      note.value='方案或条件已变化，请重新查看。'
      done.value=true
      return
    }
    if (!res.ok) throw new Error()
    done.value=true
    note.value='已保存，30 天内可跨对话使用。'
    emit('changed',deleting)
  } catch {note.value='暂时无法确认，请在「我的选购方案」中核对。'}
  finally {busy.value=false}
}
</script>
<template>
  <section class="memory-card">
    <template v-if="card.operation==='apply'">
      <b>本次筛选 · 原方案未改动</b>
      <div>{{ summary(card.conditions) || '未限制配置' }}</div>
      <small v-if="card.changed?.length">本次调整了{{ labels(card.changed) }}</small>
      <small v-if="card.removed?.length">本次不限制{{ labels(card.removed) }}</small>
    </template>
    <template v-else>
      <div v-if="card.version"><b>{{card.operation==='save'?'原方案':'已保存的条件'}}</b>{{summary(card.conditions)}}</div>
      <div v-if="card.operation==='save' && current && active && !done"><b>准备保存</b>{{summary(current.conditions)}}</div>
      <template v-if="active && !done">
        <button v-if="card.operation==='view' && card.version" :disabled="disabled" @click="emit('restore',card.version)">按此方案重新选购</button>
        <button v-else-if="card.operation==='forget'" class="remove" :disabled="disabled || busy" @click="confirm">确认删除并新建对话</button>
        <button v-else-if="current" :disabled="disabled || busy" @click="confirm">{{card.version?'确认覆盖方案':'确认保存方案'}}</button>
      </template>
      <small v-else-if="!done">历史预览，当前方案请重新查看。</small>
      <small role="status" v-if="note">{{note}}</small>
    </template>
  </section>
</template>
<style scoped>
.memory-card{background:#f5f8ff;border:1px solid #dce5fb;padding:12px;border-radius:12px;margin-top:10px;color:#344464;white-space:normal;font-size:14px;line-height:1.6;overflow-wrap:anywhere}
b,small{display:block}b{color:#1a315f}small{color:#526584;margin-top:4px}div+div{margin-top:8px}
button{width:100%;padding:9px;margin-top:10px;border-radius:9px;background:var(--blue);color:white;font-weight:600}
button.remove{color:#ac3324;background:#fff;border:1px solid #edc7c2}
</style>
