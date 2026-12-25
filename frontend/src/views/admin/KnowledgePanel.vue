<script setup lang="ts">
import ServiceLibrary from "./ServiceLibrary.vue"
import ResearchPanel from "./ResearchPanel.vue"
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { guides, type Guide, type Job, type Overview, type Part } from '../../api/knowledge'
import { RequestError } from '../../utils/request'

const props = defineProps<{ token: string; admin: boolean }>()
const emit = defineEmits<{ logout: [] }>()
const data = ref<Overview>()
const editor = ref<HTMLDialogElement>()
const review = ref<HTMLDialogElement>()
const selected = ref<Job>()
const parts = ref<Part[]>([])
const previous = ref<Part[]>([])
const busy = ref(false)
const error = ref('')
const notice = ref('')
const filter = ref('全部')
const revisions = ref<Record<string, number>>({})
const platform: Record<string,string> = {all:'通用',windows:'Windows',mac:'macOS',linux:'Linux'}
const actions: Record<string,string> = {publish:'审核发布', restore:'恢复此版本', withdraw:'撤下', retry:'重试', reject:'驳回'}
const labels: Record<string,string> = {queued:'排队中', building:'构建中', ready:'待审核', rejected:'已驳回', failed:'构建失败'}
const draft = reactive<Guide>({product:'Revit', release:'', topic:'storage', platform:'all', title:'', url:'', reviewed:'', expires:'', body:''})
const slot = computed(()=>[draft.product,draft.release.trim().toLowerCase(),draft.platform,draft.topic].join('|'))
const revision = computed(()=>revisions.value[slot.value] || 0)
const rows = computed(()=>(data.value?.jobs || []).filter(row=>filter.value==='全部'||status(row)===filter.value))
const displayTime = (ts:number) => new Date(ts*1000).toLocaleString('zh-CN',{hour12:false})
const working = (row:Job) => ['queued','building'].includes(row.status)
function status(row:Job) {
  if (row.status==='rejected' || row.status==='failed' || working(row)) return labels[row.status]
  if (row.expired) return '已失效'
  if (row.status==='ready') return row.base===row.revision?'待审核':'已过时'
  return row.id===row.active?'生效中':'历史版本'
}

function report(e: unknown) {
  if (e instanceof RequestError && e.status===401) emit('logout')
  error.value = e instanceof RequestError ? e.message : '暂时无法读取资料，请刷新核对操作结果'
}
let timer: number | undefined
let mounted = true
let generation = 0
async function refresh() {
  const current = ++generation
  window.clearTimeout(timer)
  try {
    const state = await guides<Overview>(props.token)
    if (!mounted || current!==generation) return
    data.value = state
    if (state.jobs.some(working)) timer=window.setTimeout(refresh, 1800)
  } catch (e) { if (mounted && current===generation) report(e) }
}
onMounted(refresh)
onUnmounted(()=>{ mounted=false; window.clearTimeout(timer) })

function edit() {
  revisions.value = {...data.value?.revisions}
  notice.value=error.value=''
  editor.value?.showModal()
}
async function readFile(event: Event) {
  const input=event.target as HTMLInputElement
  const file=input.files?.[0]
  if (!file) return
  input.value=''
  error.value=''
  if (!/\.(txt|md)$/i.test(file.name) || file.size>80000) {
    error.value='请选择不超过 80 KB 的 Markdown、TXT 文件'
    return
  }
  try {
    const text=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer())
    if (text.length>20000) throw new Error()
    draft.body=text
  } catch { error.value='文件需为 UTF-8 编码，正文最多 20000 字' }
}
function summary(row: Job) {
  return row.kind ? [data.value?.service_types[row.kind],data.value?.service_topics[row.topic],row.key,
    ['faq','policy'].includes(row.kind)?'顾客可查':'仅员工'].join(' · ')
    : row.product+' '+row.release+' · '+platform[row.platform]+' · '+data.value?.topics[row.topic]
}
function submitted(id:number) {
  filter.value='全部'
  notice.value='已提交任务 #'+id+'，完成后请审核分段。'
  error.value=''
  refresh()
}
const hints = ref<Partial<Guide>>()
async function suggest(use_model=false) {
  if (use_model && !window.confirm('将当前标题和正文交给已配置的模型辅助整理，可能产生调用费用。确认已脱敏并继续？')) return
  busy.value=true
  error.value=''
  hints.value=undefined
  try {
    const text = draft.title+'\n'+draft.body
    const suggestions = await guides<Partial<Guide>>(props.token,'/suggest',{kind:'guide',text,use_model})
    if(text===draft.title+'\n'+draft.body) hints.value=suggestions
  } catch(e) { report(e) } finally {busy.value=false}
}
async function submit() {
  busy.value=true
  error.value=''
  try {
    const item=await guides<{id:number}>(props.token,'',{draft,revision:revision.value})
    hints.value=undefined
    editor.value?.close()
    filter.value='全部'
    notice.value='已提交任务 #'+item.id+'，构建完成后请核对分段并发布。'
    draft.body=draft.title=draft.url=''
    await refresh()
  } catch (e) { report(e) } finally { busy.value=false }
}
async function inspect(row:Job) {
  error.value=notice.value=''
  busy.value=true
  try {
    const load=(id:number)=>guides<Part[]>(props.token,'/'+id+'/preview')
    ;[parts.value,previous.value]=await Promise.all([load(row.id), row.active && row.active!==row.id ? load(row.active) : Promise.resolve([])])
    selected.value=row
    review.value?.showModal()
  } catch(e) { report(e) } finally { busy.value=false }
}
async function decide(row:Job, action:string) {
  if (!window.confirm('确认'+actions[action]+' #'+row.id+'「'+row.title+'」？')) return
  busy.value=true
  error.value=''
  try {
    await guides(props.token,'/'+row.id,{action,revision:row.revision})
    notice.value=actions[action]+'成功。'
    review.value?.close()
    await refresh()
  } catch(e) { report(e); await refresh() } finally { busy.value=false }
}
</script>

<template>
  <section class="knowledge">
    <ResearchPanel :token="token" :admin="admin" />
    <ServiceLibrary v-if="data?.service_types" :state="data" :token="token" @submitted="submitted" @logout="emit('logout')" />
    <div class="bar">
      <div class="filters">
        <button v-for="name in ['全部','待审核','生效中','历史版本']" :key="name" :aria-pressed="filter===name" @click="filter=name">{{ name }}</button>
      </div>
      <button :disabled="busy" @click="error=''; refresh()">刷新</button>
      <button class="primary" :disabled="!data || busy" @click="edit">＋ 新增资料</button>
    </div>
    <p role="status" v-if="notice">{{ notice }}</p>
    <p role="alert" v-if="error">{{ error }}</p>
    <div class="sheet">
      <div v-if="!rows.length" class="empty">
        <h3>{{ data ? (filter==='全部'?'尚未添加补充资料':'没有符合条件的资料') : '正在读取资料' }}</h3>
        <p>这里管理选购助手的补充依据。内置资料和商城筛选规则单独维护。</p>
      </div>
      <article class="row" v-for="row in rows" :key="row.id">
        <div class="name"><strong>{{ row.title }}</strong>
          <small>{{ summary(row) }} · #{{ row.id }}</small>
          <small v-if="row.error" role="alert">{{ row.error }}</small>
        </div>
        <div><span class="pill" :class="{live:status(row)==='生效中',pending:status(row)==='待审核'}">{{ status(row) }}</span>
          <small>{{ row.expires }} 失效</small></div>
        <button :disabled="busy || working(row)" @click="inspect(row)">{{ status(row)==='待审核' && admin?'核对资料':'查看详情' }}</button>
      </article>
    </div>
    <details v-if="data?.events.length">
      <summary>最近发布记录</summary>
      <p v-for="(item,i) in data.events" :key="i">{{ displayTime(item.created) }}　员工 #{{ item.actor }}　{{ actions[item.action] }} #{{ item.job }}　版本 {{ item.revision }}</p>
    </details>
    <dialog ref="editor" @input="hints=undefined" @cancel="busy && $event.preventDefault()">
      <form @submit.prevent="submit">
        <header><h2>新增补充资料</h2><button type="button" :disabled="busy" @click="editor?.close()">关闭</button></header>
        <div class="grid">
          <label>软件<select v-model="draft.product"><option v-for="(_,key) in data?.sources" :key="key">{{ key }}</option></select></label>
          <label>软件版本<input required placeholder="如 2026、5.6" v-model.trim="draft.release" maxlength="16"></label>
          <label>适用平台<select v-model="draft.platform"><option v-for="(v,k) in platform" :key="k" :value="k">{{ v }}</option></select></label>
          <label>资料主题<select v-model="draft.topic"><option v-for="(v,k) in data?.topics" :key="k" :value="k">{{ v }}</option></select></label>
          <label>核对日期<input type="date" required v-model="draft.reviewed"></label>
          <label>失效日期<input type="date" required v-model="draft.expires"></label>
        </div>
        <label>资料标题<input required minlength="2" maxlength="80" v-model.trim="draft.title"></label>
        <label>厂商原文链接<input required type="url" :placeholder="'https://'+data?.sources[draft.product]+'/'" v-model.trim="draft.url"></label>
        <label>导入资料<input type="file" accept=".md,.txt" @change="readFile"></label>
        <label>核对后的正文<textarea required maxlength="20000" rows="6" v-model="draft.body" placeholder="可直接粘贴，用空行或 Markdown 标题分隔。每段需包含独立、完整的适用条件。"></textarea></label>
        <div v-if="draft.body" class="hints">
          <button type="button" :disabled="busy" @click="suggest()">识别资料字段</button>
          <button type="button" v-if="data?.intake_model" :disabled="busy" @click="suggest(true)">模型辅助识别</button>
          <p v-if="hints">{{ [hints.product,hints.release,platform[hints.platform||''],data?.topics[hints.topic||'']].filter(Boolean).join(' · ') || '未识别到明确字段，请手动填写。' }}
            <button v-if="Object.keys(hints).length" type="button" @click="Object.assign(draft,hints);hints=undefined">采纳已识别字段</button>
          </p>
        </div>
        <p>{{ revision ? '此范围当前为版本 '+revision+'，发布后将替换该范围的补充资料。' : '提交后只会构建索引，审核发布前顾客无法检索。' }}</p>
        <p v-if="error" role="alert">{{ error }}</p>
        <footer><button :disabled="busy || !draft.body.trim()" class="primary">提交构建</button></footer>
      </form>
    </dialog>
    <dialog ref="review">
      <div v-if="selected" class="preview">
        <header><h2>{{ selected.title }}</h2><button @click="review?.close()">关闭</button></header>
        <p>{{ summary(selected) }} · {{ status(selected) }}</p>
        <a v-if="!selected.kind" :href="selected.url" target="_blank" rel="noopener noreferrer">核对厂商原文 ↗</a>
        <p>员工 #{{ selected.author }} 提交 · {{ selected.reviewed }} 核对 · {{ selected.expires }} 起失效</p>
        <p>{{ parts.length }} 段 · 新建向量 {{ selected.built }} 条 · 复用 {{ parts.length-selected.built }} 条</p>
        <p v-if="selected.kind">{{ ['faq','policy'].includes(selected.kind)?'审核发布后顾客可查，请逐项确认公开内容。':'仅限员工检索。' }}</p>
        <article v-if="parts[0]?.parent" class="chunk"><strong>命中片段时返回的完整正文</strong><p>{{ parts[0].parent }}</p></article>
        <details v-if="previous.length"><summary>对照当前版本 #{{ selected.active }}</summary>
          <p v-if="previous[0]?.parent" style="white-space:pre-wrap">{{ previous[0].parent }}</p>
          <p v-for="(item,i) in previous" :key="i"><span v-if="item.page">第 {{ item.page }} 页 · </span>{{ item.heading }}　{{ item.body }}</p>
        </details>
        <article class="chunk" v-for="(item,i) in parts" :key="i"><strong>{{ i+1 }} · {{ item.heading }}</strong>
          <a v-if="item.page" :href="selected.url.split('#')[0]+'#page='+item.page" target="_blank" rel="noopener noreferrer"> · 第 {{ item.page }} 页 ↗</a>
          <p>{{ item.body }}</p></article>
        <p v-if="status(selected)==='已过时'">已发布其他版本，请重新核对最新内容后再提交。</p>
        <p v-if="selected.error || error" role="alert">{{ error || selected.error }}</p>
        <footer v-if="!busy">
          <button v-if="selected.status==='failed'" @click="decide(selected,'retry')">重试</button>
          <template v-if="admin">
            <button v-if="selected.status==='ready'" @click="decide(selected,'reject')">驳回</button>
            <button v-if="status(selected)==='待审核'" class="primary" @click="decide(selected,'publish')">审核发布</button>
            <button v-if="selected.active===selected.id" @click="decide(selected,'withdraw')">撤下</button>
            <button v-if="status(selected)==='历史版本'" @click="decide(selected,'restore')">恢复此版本</button>
          </template>
        </footer>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.hints{margin-top:12px}.chunk p{white-space:pre-wrap}
.knowledge{padding-bottom:40px;font-size:14px}
.bar,header,footer,.row,.filters{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.bar,.sheet,details{margin-bottom:18px}
.filters,.name,header h2{margin-right:auto}
.filters{gap:4px}
.filters button{border-color:transparent;background:none;color:#63718a}
.filters [aria-pressed=true]{background:#e4ecff;color:#204ac0}
.sheet,dialog,.chunk{background:white;border:1px solid #e2e7f0;border-radius:15px}
.empty{text-align:center;padding:56px 20px}
.row{padding:20px 24px;gap:24px}
.row+.row{border-top:1px solid #edf0f6}
.name{flex:1;min-width:160px;overflow-wrap:anywhere}
small{display:block;margin-top:7px;color:#65708a}
.pill{display:inline-block;background:#eff1f5;color:#455571;border-radius:6px;padding:3px 8px;font-size:12px}
.live{color:#05694b;background:#e2f7ee}.pending{color:#955805;background:#fff1d9}
button,input,select,textarea{font:inherit;padding:9px 13px;border-radius:9px;border:1px solid #d3dcea;background:white;color:inherit}
button,a,summary{color:#164bce;cursor:pointer;font-weight:550}
button:disabled{opacity:.55;cursor:default}.primary{color:white;background:#2455e5;border-color:transparent}
dialog{width:min(650px,94%);max-height:90dvh;padding:0;color:inherit}
dialog::backdrop{background:#10183369}
form,.preview{padding:25px;overflow-wrap:anywhere}
h2{margin:0;font-size:21px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 16px}
label{display:block;margin-top:15px;font-weight:550}
input,select,textarea{display:block;width:100%;margin-top:6px;font-weight:400}
textarea{line-height:1.65;resize:vertical}
p{color:#566480;line-height:1.65}
[role=alert]{color:#ab3324}[role=status]{color:#08724b}
footer{justify-content:flex-end;margin-top:18px}.chunk{padding:14px 16px;margin-top:12px;background:#f8faff}.chunk p{margin:5px 0}
</style>
