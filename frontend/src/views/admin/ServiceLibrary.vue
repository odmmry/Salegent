<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { guides, type Overview, type Part, type ServiceDoc, type ServiceHit, type ServiceKind } from '../../api/knowledge'
import { RequestError } from '../../utils/request'

const props = defineProps<{token:string; state:Overview}>()
const emit = defineEmits<{submitted:[number]; logout:[]}>()
const example:Record<ServiceKind,string> = {
  faq:'一个问题对应一条完整答案。请在上方填写问题，此处只填答案。',
  policy:'## 适用范围\n填写具体条件。\n\n## 例外情况\n列出限制和例外。检索命中任一段时会返回全文。',
  case:'问题：用户反馈的现象\n原因：已核实的原因或未知\n排查：如何复核\n处理：最终采取的措施',
  table:'型号 | 内存 | 存储\n演示机 A | 16 GB | 512 GB\n演示机 B | 32 GB | 1 TB',
  article:'支持 Markdown 标题与空行。超长连续文本按 180 字切分，相邻窗口重叠 30 字。'
}
const blank = (kind:ServiceKind):ServiceDoc => ({kind,key:'',title:'',topic:'general',body:'',reviewed:'',expires:''})
const doc = reactive(blank('faq'))
const dialog = ref<HTMLDialogElement>()
const revisions = ref<Record<string,number>>({})
const version = computed(()=>revisions.value['service|'+doc.kind+'|'+doc.key]||0)
const preview = ref<Part[]>([])
const text = ref('')
const query = ref('')
const kind = ref('')
const hits = ref<ServiceHit[]>()
const error = ref('')
const busy = ref(false)
const note = ref('')
const isPublic = computed(()=>['faq','policy'].includes(doc.kind))
watch(doc,()=>{preview.value=[];error.value=''}, {flush:'sync'})
watch([query,kind,()=>props.state.revisions],()=>{hits.value=undefined})

function open() {
  revisions.value={...props.state.revisions}
  error.value=note.value=''
  preview.value=[]
  dialog.value?.showModal()
}
function change(e:Event) {
  const next = (e.target as HTMLSelectElement).value as ServiceKind
  if((doc.body || doc.title || text.value || doc.key) && !window.confirm('更换资料类型将清空当前草稿，继续吗？')) {
    (e.target as HTMLSelectElement).value=doc.kind
    return
  }
  Object.assign(doc,blank(next))
  text.value=note.value=''
}
async function execute(task:()=>Promise<void>) {
  busy.value=true
  error.value=''
  try { await task() } catch(e) {
    if(e instanceof RequestError && e.status===401) emit('logout')
    error.value=e instanceof RequestError?e.message:'本次操作未完成，请重试。'
  } finally {busy.value=false}
}
function lookup() {
  execute(async()=>{
    hits.value=undefined
    hits.value=await guides<ServiceHit[]>(props.token,'/lookup',{query:query.value,kind:kind.value||null})
  })
}
function extract(use_model=false) {
  if(use_model && !window.confirm('确认已移除姓名、电话、订单号等隐私信息？脱敏后的文本将发送给配置的模型，可能产生调用费用。')) return
  execute(async()=>{
    const result=await guides<{body?:string;topic?:string;lines?:Record<string,number>}>(props.token,'/suggest',
      {kind:doc.kind,text:doc.kind==='case'?text.value:doc.title+'\n'+doc.body,use_model})
    if(result.body) doc.body=result.body
    if(result.topic) doc.topic=result.topic
    note.value=result.lines ? '摘录自非空行 '+Object.entries(result.lines).map(([k,n])=>k+' '+n).join(' · ')+'。请逐项核对。' : '请核对主题建议。'
  })
}
function submit() {
  execute(async()=>{
    if(!preview.value.length) {
      preview.value=await guides<Part[]>(props.token,'/split',doc)
      return
    }
    const result=await guides<{id:number}>(props.token,'',{draft:doc,revision:version.value})
    dialog.value?.close()
    Object.assign(doc,blank('faq'))
    emit('submitted',result.id)
  })
}
</script>

<template>
  <section class="service-library">
    <header><strong>商城服务知识</strong><button class="primary" :disabled="busy" @click="open">＋ 新增商城资料</button></header>
    <form @submit.prevent="lookup" class="lookup">
      <select v-model="kind" aria-label="检索类型" :disabled="busy">
        <option value="">全部类型</option>
        <option v-for="(label,k) in state.service_types" :key="k" :value="k">{{label}}</option>
      </select>
      <input v-model.trim="query" required maxlength="200" :disabled="busy" aria-label="员工检索" placeholder="搜索已发布的问答、政策、案例或内部资料">
      <button :disabled="busy">检索</button>
    </form>
    <small>员工可检索全部生效资料。购物助手只能查阅已发布的常见问答和商城政策。</small>
    <p v-if="error && !dialog?.open" role="alert">{{error}}</p>
    <p v-if="hits && !hits.length">未找到生效资料</p>
    <article v-for="hit in hits" :key="hit.id">
      <strong>{{hit.title}}</strong>
      <small>{{state.service_types[hit.kind]}} · {{hit.heading}} · {{hit.reviewed}} 核对</small>
      <p>{{hit.text}}</p>
    </article>
    <dialog ref="dialog" @cancel="busy && $event.preventDefault()" @close="text='';error='';note=''">
      <form @submit.prevent="submit">
        <header><h2>新增商城资料</h2><button type="button" :disabled="busy" @click="dialog?.close()">关闭</button></header>
        <fieldset :disabled="busy">
          <div class="pair">
            <label>资料类型<select :value="doc.kind" @change="change">
              <option v-for="(label,k) in state.service_types" :key="k" :value="k">{{label}}</option>
            </select></label>
            <label>业务主题<select v-model="doc.topic"><option v-for="(label,k) in state.service_topics" :key="k" :value="k">{{label}}</option></select></label>
          </div>
          <small>{{isPublic?'审核发布后顾客可查。请确认所有文字适合公开。':'仅供员工检索。请先移除个人信息及订单、支付编号。'}}</small>
          <label>资料编号<input required v-model.trim="doc.key" minlength="2" maxlength="48" placeholder="如 return-shipping，使用小写英文、数字、短横线或下划线"></label>
          <small>{{version?'已有版本 '+version+'，审核发布后会替换当前版本。':'同类型资料使用相同编号可更新版本。'}}</small>
          <div class="pair">
            <label>核对日期<input type="date" required v-model="doc.reviewed"></label>
            <label>失效日期<input type="date" required v-model="doc.expires"></label>
          </div>
          <label>{{doc.kind==='faq'?'常见问题':'资料标题'}}<input v-model.trim="doc.title" minlength="2" maxlength="80" required></label>
          <details v-if="doc.kind==='case'">
            <summary>从脱敏记录中提炼案例</summary>
            <small>临时输入不会写入知识库。请先移除隐私，整理会替换下方正文。可直接在下方手工填四项。</small>
            <textarea v-model="text" aria-label="脱敏记录" rows="5" :placeholder="example.case" maxlength="6000"></textarea>
            <button type="button" :disabled="!text.trim()" @click="extract()">按字段整理</button>
            <button v-if="state.intake_model" type="button" :disabled="!text.trim()" @click="extract(true)">模型提炼</button>
          </details>
          <label>{{doc.kind==='faq'?'完整答案':'核对后的正文'}}<textarea v-model.trim="doc.body" rows="5" :maxlength="doc.kind==='faq'?180:doc.kind==='policy'?1200:20000" :placeholder="example[doc.kind]" required></textarea></label>
          <button v-if="state.intake_model && doc.kind!=='case'" type="button" :disabled="!doc.body" @click="extract(true)">模型建议主题</button>
          <small v-if="note">{{note}}</small>
          <section v-if="preview.length"><h3>预览 · {{preview.length}} 个检索片段</h3>
            <article v-for="(p,i) in preview" :key="i"><strong>{{p.heading}}</strong><p>{{p.body}}</p></article>
          </section>
          <p role="alert" v-if="error">{{error}}</p>
          <footer><button class="primary">{{busy?'处理中…':preview.length?'提交构建':'预览分块'}}</button></footer>
        </fieldset>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.service-library{margin-bottom:22px;padding:18px 20px;border:1px solid #e2e7f0;border-radius:15px;background:white}
header,.lookup,footer{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.lookup{margin:14px 0 8px}.lookup input{flex:1;min-width:170px}
small{color:#586681;display:block;line-height:1.6;margin-top:6px}
button,input,select,textarea{font:inherit;color:inherit;border:1px solid #d3dcea;border-radius:9px;padding:9px 12px;background:white}
button,summary{cursor:pointer;color:#164bce;font-weight:550}
.primary{background:#2455e5;color:white;border-color:transparent}
button:disabled{opacity:.55;cursor:wait}
dialog{width:min(650px,94%);max-height:90dvh;padding:24px;border:0;border-radius:16px;color:inherit}
dialog::backdrop{background:#10183369}fieldset{padding:0;border:none;margin:0;min-width:0}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
label,details{display:block;margin-top:14px}h2{margin:0;font-size:20px}
label input,label select,textarea{display:block;width:100%;margin-top:6px;line-height:1.55}
article{border-top:1px solid #edf0f6;padding-top:12px;margin-top:14px}
p{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.6;margin:6px 0}
[role=alert]{color:#ab3324}footer{margin-top:16px;justify-content:flex-end}
</style>
