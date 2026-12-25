<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import Icon from '../../components/Icon.vue'

type Conversation = { continuation: string; title: string; updated: number; revision: number }
type Cursor = { expires: number; continuation: string }
defineProps<{current?:string}>()
const emit = defineEmits<{back:[]; select:[key:string,version:number]; removed:[key:string]; close:[]}>()
const rows = ref<Conversation[]>([])
const before = ref<Cursor>()
const confirming = ref('')
const busy = ref(false)
const notice = ref('')
const back = ref<HTMLButtonElement>()
const controller = new AbortController()
const dates = new Intl.DateTimeFormat('zh-CN', {month:'long', day:'numeric', hour:'2-digit', minute:'2-digit'})

function post(path:string, body:object) {
  return fetch('/api/user/agent/conversations'+path, {
    method:'POST', headers:{'Content-Type':'application/json'}, signal:controller.signal,
    body:JSON.stringify(body),
  })
}

// 仅在用户打开列表时加载标题。切换对话后由聊天窗口重新拉取最新版本。
async function load(more=false) {
  if (busy.value) return
  busy.value = true
  notice.value = confirming.value = ''
  try {
    const res = await post('', more ? {before:before.value} : {})
    if (!res.ok) throw new Error()
    const page = await res.json()
    rows.value = more ? [...rows.value, ...page.items] : page.items
    before.value = page.before
  } catch {
    notice.value = '暂时无法读取历史对话，请确认登录状态。'
  } finally { busy.value = false }
}

async function remove(row:Conversation) {
  if (busy.value || confirming.value !== row.continuation) return
  busy.value = true
  notice.value = ''
  try {
    const res = await post('/delete', {continuation:row.continuation,revision:row.revision})
    if (!res.ok) {
      notice.value = res.status === 409 ? '对话有变动，请刷新列表后再确认。' : '删除失败，请刷新后重试。'
      return
    }
    rows.value = rows.value.filter(item=>item.continuation !== row.continuation)
    if (!controller.signal.aborted) emit('removed', row.continuation)
  } catch { notice.value = '未能确认删除结果，请刷新列表。' }
  finally { busy.value = false; confirming.value = '' }
}
onMounted(()=>{ back.value?.focus(); void load() })
onUnmounted(()=>controller.abort())
</script>

<template>
  <section aria-label="历史对话">
    <div class="bar">
      <button ref="back" aria-label="返回对话" @click="emit('back')"><Icon name="next"/></button>
      <strong>历史对话</strong>
      <button aria-label="关闭购物助手" @click="emit('close')"><Icon name="close"/></button>
    </div>
    <div class="threads">
      <p>每段对话独立保留，最后一次互动 7 天后过期。</p>
      <p v-if="notice" role="alert">{{ notice }} <button @click="load()">刷新列表</button></p>
      <p v-else-if="!rows.length && !busy && !before">暂无历史对话</p>
      <div class="entry" v-for="row in rows" :key="row.continuation" :class="{active:row.continuation===current}">
        <button class="title" :disabled="busy" @click="emit('select',row.continuation,row.revision)">
          <span>{{row.title}}</span>
          <small>{{dates.format(row.updated*1000)}} <b v-if="row.continuation===current">当前对话</b></small>
        </button>
        <button class="delete" :disabled="busy" :aria-label="'删除对话 '+row.title" @click="confirming=row.continuation">删除</button>
        <div class="confirm" v-if="confirming===row.continuation">
          <span>删除后无法恢复，订单和已保存的方案会保留。</span>
          <button :disabled="busy" @click="confirming=''">取消</button>
          <button class="danger" :disabled="busy" @click="remove(row)">确认删除</button>
        </div>
      </div>
      <p v-if="busy" role="status">正在处理…</p>
      <button v-else-if="before" class="more" @click="load(true)">查看更多对话</button>
    </div>
  </section>
</template>

<style scoped>
section{position:absolute;inset:0;z-index:2;background:#f6f8fc;display:flex;flex-direction:column}
.bar{display:flex;gap:12px;align-items:center;padding:17px 16px;background:white;border-bottom:1px solid var(--line)}
.bar strong{flex:1}.bar button{padding:6px;color:#556380}.bar button:first-child{transform:rotate(180deg)}
.threads{overflow:auto;overscroll-behavior:contain;padding:16px}
p,.delete,small{color:#556380;font-size:13px}p{margin:0 0 14px}
.entry{display:flex;align-items:center;flex-wrap:wrap;background:white;border-radius:14px;border:1px solid var(--line);margin-bottom:10px;padding:5px}
.active{border-color:var(--blue)}b,p button,.more{color:var(--blue)}b{margin-left:6px}
.title{flex:1;min-width:0;display:block;text-align:left;padding:10px;font-weight:600;font-size:15px}
.title span{display:block;white-space:nowrap;text-overflow:ellipsis;overflow:hidden}
small{display:block;margin-top:6px;font-weight:400}
.delete,.confirm button,.more{padding:10px}.danger,.delete:hover{color:#ba2543}
.confirm{width:100%;padding:10px 10px 0;border-top:1px solid var(--line);font-size:13px;text-align:right}
.confirm span{display:block;text-align:left;line-height:1.6}
.more{width:100%}
</style>
