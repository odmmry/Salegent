<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Storefront } from '../../types/product'
import { request, RequestError } from '../../utils/request'

const props = defineProps<{ catalog: Storefront; token: string; busy: boolean }>()
const emit = defineEmits<{ refresh: [message: string]; logout: [] }>()
const dialog = ref<HTMLDialogElement>()
const id = ref(''), label = ref(''), error = ref(''), saving = ref(false)
const types = { STRING:'文本', CAPACITY:'容量（GB / TB）', INTEGER:'正整数', NUMBER:'数值', BOOLEAN:'是 / 否', ENUM:'枚举' }
type Row = { key: string; required: boolean; filterable: boolean; fresh: boolean;
  label: string; dataType: keyof typeof types; unit: string; choices: string }
const rows = ref<Row[]>([])
const library = computed(() => {
  const all = Object.values(props.catalog.templates).flatMap(t=>t.fields)
  return [...new Map(all.map(f=>[f.key,f])).values()]
})
const selected = ref('')
const available = computed(()=>library.value.filter(f=>!rows.value.some(row=>row.key===f.key)))
function open() {
  id.value = label.value = selected.value = error.value = ''
  rows.value = []
  dialog.value?.showModal()
}
function add(fresh: boolean) {
  const field = fresh ? undefined : available.value.find(f=>f.key===selected.value)
  if (!fresh && !field) return
  rows.value.push({fresh, key:field?.key??'', label:field?.label??'', dataType:field?.dataType??'STRING',
    unit:field?.unit??'', required:false, filterable:true, choices:''})
  selected.value = ''
}
async function save() {
  if (saving.value || !rows.value.length) return
  const fields = rows.value.map(({key,required,filterable,fresh,label,dataType,unit,choices})=>{
    const link = {key, required, filterable}
    return fresh ? {...link,label,dataType,unit:['NUMBER','INTEGER'].includes(dataType)?unit:'',
      options:dataType==='ENUM'?choices.split(/[,，]/).map(v=>v.trim()):[]} : link
  })
  saving.value = true
  error.value = ''
  try {
    await request('/admin/product/types', { method:'POST',
      headers:{'Content-Type':'application/json','X-Staff-Session':props.token},
      body:JSON.stringify({id:id.value,label:label.value,fields}) })
    dialog.value?.close()
    emit('refresh', '品类已创建，可在新增商品时选择。')
  } catch (e) {
    if (e instanceof RequestError && e.status===401) emit('logout')
    error.value = e instanceof RequestError ? e.message : '请刷新核对品类是否已保存。'
  } finally { saving.value=false }
}
</script>

<template>
  <button :disabled="busy" @click="open">新增品类</button>
  <dialog ref="dialog" aria-label="新增品类" @cancel="saving && $event.preventDefault()">
    <form @submit.prevent="save">
      <header><strong>新增品类</strong><button type="button" :disabled="saving" @click="dialog?.close()">取消</button></header>
      <fieldset :disabled="saving">
        <div class="pair">
          <label>品类名称<input required v-model.trim="label" maxlength="40" placeholder="智能手表"></label>
          <label>品类代码<input required v-model.trim="id" pattern="[a-z][a-z0-9_]{0,47}" placeholder="smart_watch"></label>
        </div>
        <h3>规格属性</h3>
        <p>代码以小写字母开头，可含数字和下划线。已有属性可直接复用，必填和筛选开关只影响当前品类。</p>
        <div class="tools">
          <select v-model="selected" aria-label="选择已有属性">
            <option value="">选择已有属性</option>
            <option v-for="f in available" :key="f.key" :value="f.key">{{ f.label }} {{ f.unit }} · {{ f.key }}</option>
          </select>
          <button type="button" :disabled="!selected || rows.length>=40" @click="add(false)">复用</button>
          <button type="button" :disabled="rows.length>=40" @click="add(true)">＋ 新属性</button>
        </div>
        <section v-for="(row,i) in rows" :key="i">
          <div v-if="row.fresh" class="pair">
            <label>属性名称<input required v-model.trim="row.label" maxlength="40" placeholder="心率监测"></label>
            <label>属性代码<input required v-model.trim="row.key" pattern="[a-z][a-z0-9_]{0,47}" placeholder="heart_rate"></label>
            <label>数据类型<select v-model="row.dataType"><option v-for="(name,k) in types" :value="k" :key="k">{{ name }}</option></select></label>
            <label v-if="['NUMBER','INTEGER'].includes(row.dataType)">单位<input v-model.trim="row.unit" maxlength="16" placeholder="如 g"></label>
            <label v-if="row.dataType==='ENUM'">可选值<input required v-model="row.choices" placeholder="用逗号分隔"></label>
          </div>
          <strong v-else>{{ row.label }} {{ row.unit }} · {{ types[row.dataType] }}</strong>
          <div class="tools">
            <label><input type="checkbox" v-model="row.required">必填</label>
            <label><input type="checkbox" v-model="row.filterable">允许筛选</label>
            <button type="button" @click="rows.splice(i,1)">移除</button>
          </div>
        </section>
      </fieldset>
      <footer><span role="alert">{{ error }}</span><button class="primary" :disabled="saving || !rows.length">保存品类</button></footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog{padding:0;border:0;border-radius:16px;width:min(660px,94vw);max-height:88dvh;color:#182039}
dialog::backdrop{background:#101a335e}
header,footer,.tools{display:flex;gap:12px;align-items:center;justify-content:space-between}
header,footer{position:sticky;background:white;padding:16px 22px;z-index:1}
header{top:0;border-bottom:1px solid #e1e7ef}footer{bottom:0;border-top:1px solid #e1e7ef}
fieldset{min-width:0;padding:18px 22px;margin:0;border:0;font-size:14px}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
input:not([type=checkbox]),select{width:100%;min-width:0;margin-top:5px}
button,input,select{font:inherit;border:1px solid #d5deeb;background:white;border-radius:9px;padding:9px 12px;color:#183250}
button{cursor:pointer;white-space:nowrap}button:disabled{opacity:.55;cursor:default}
.tools{margin-top:12px}.tools select{margin:0}.tools label{white-space:nowrap}
section{margin-top:14px;padding:14px;border-radius:12px;background:#f4f7fc}
p{color:#52637b;line-height:1.6}.primary{background:#2156df;color:white}[role=alert]{color:#ac1832}
@media(max-width:500px){.pair{grid-template-columns:1fr}.tools{flex-wrap:wrap}}
</style>
