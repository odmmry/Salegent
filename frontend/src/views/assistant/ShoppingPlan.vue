<script setup lang="ts">
import { ref, watch } from 'vue'
import { summary, type Conditions } from './planSummary'
type Plan = {version:string; conditions:Conditions}
const props = defineProps<{current?:{snapshot:string; conditions:Conditions}; continuation?:string; disabled:boolean}>()
const emit = defineEmits<{restore:[version:string]}>()
const saved = ref<Plan|null>()
const note = ref('')
const busy = ref(false)
watch(()=>props.current,()=>note.value='')
async function sync(operation:'get'|'save'|'delete') {
  if (busy.value) return
  busy.value=true
  note.value=''
  try {
    const response=await fetch('/api/user/agent/plan',{method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({operation,version:saved.value?.version,continuation:props.continuation,snapshot:props.current?.snapshot})})
    if (response.status===409) {
      saved.value=undefined
      note.value='方案已变化，请重新读取。'
      return
    }
    if (!response.ok) throw new Error()
    saved.value=await response.json()
    note.value=operation==='save'?'已保存，30 天内可跨登录使用。':operation==='delete'?'已删除保存的方案。':''
  } catch { note.value='暂时无法更新方案，请重试。' }
  finally {busy.value=false}
}
</script>
<template>
  <details @toggle="($event.target as HTMLDetailsElement).open && sync('get')">
    <summary>我的选购方案</summary>
    <div v-if="saved">
      <b>已保存</b> {{summary(saved.conditions)}}
      <div><button :disabled="busy || disabled" @click="emit('restore',saved.version)">新对话中继续选购</button>
        <button :disabled="busy || disabled" @click="sync('delete')">删除</button></div>
    </div>
    <div v-if="current">
      <b>本次筛选</b> {{summary(current.conditions)}}
      <div><button :disabled="busy || disabled || saved===undefined" @click="sync('save')">{{saved?'用本次条件覆盖':'保存本次条件'}}</button></div>
    </div>
    <small>只保存列出的条件，不保存订单、价格或聊天。也可以说「按保存的方案推荐，这次预算改为 6500 元」。</small>
    <p role="status" v-if="note">{{note}}</p>
    <button v-if="saved===undefined && !busy" @click="sync('get')">重新读取</button>
  </details>
</template>
<style scoped>
details{padding:9px 14px;font-size:13px;background:white;border:1px solid #e1e7f0;border-radius:12px;margin-bottom:12px;line-height:1.7;overflow-wrap:anywhere}
summary,button{color:var(--blue);cursor:pointer;font-weight:600}
div{margin:5px 0}
button{padding:6px 10px;background:#edf2ff;margin-right:6px;border-radius:8px}
small{color:#556583}p{margin:3px 0}
</style>
