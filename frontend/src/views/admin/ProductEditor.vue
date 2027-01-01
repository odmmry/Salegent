<script setup lang="ts">
import ProductTypeEditor from './ProductTypeEditor.vue'
import { computed, ref, onUnmounted } from 'vue'
import type { Storefront, Group } from '../../types/product'
import { request, RequestError } from '../../utils/request'

const props = defineProps<{ catalog: Storefront; matches: string[]; token: string; busy: boolean }>()
const emit = defineEmits<{ refresh: [message: string]; logout: [] }>()
type Row = { skuId: string; attributes: Record<string,string>; price?: string; stock?: string; shipping?: string }
const rows = ref<Row[]>([])
const photos = ref<{ url: string; file?: File }[]>([])
const modal = ref<HTMLDialogElement>()
const form = ref({ spuId: '', category: '', brand: '', name: '', contentVersion: 0 })
const saving = ref(false)
const error = ref('')
const groups = computed(() => props.catalog.groups.filter(g => g.variants.some(v => props.matches.includes(v.skuId))))
const fields = computed(() => {
  const category = props.catalog.categories.find(c => c.id === form.value.category)
  return category ? props.catalog.templates[category.template].fields : []
})

function addRow() {
  rows.value.push({ skuId: '', attributes: { ...rows.value.at(-1)?.attributes }, price: '', stock: '0', shipping: '0' })
}

function open(group?: Group) {
  const m = group?.model
  form.value = { spuId: m?.id ?? '', name: m?.name ?? '', brand: m?.brand ?? '',
    category: m?.category ?? props.catalog.categories[0].id, contentVersion: m?.contentVersion ?? 0 }
  photos.value = m?.images.map(url => ({url})) ?? []
  rows.value = group?.variants.map(v => ({ skuId: v.skuId, attributes: {...v.attributes} })) ?? []
  if (!group) addRow()
  error.value = ''
  modal.value?.showModal()
  modal.value?.scrollTo(0, 0)
}

function clearPhotos() {
  for (const p of photos.value) if (p.file) URL.revokeObjectURL(p.url)
  photos.value = []
}
onUnmounted(clearPhotos)

function remove(index: number) {
  const [photo] = photos.value.splice(index, 1)
  if (photo.file) URL.revokeObjectURL(photo.url)
}

function select(event: Event) {
  const input = event.target as HTMLInputElement
  error.value = ''
  for (const file of Array.from(input.files ?? [])) {
    if (photos.value.length === 4 || file.size > 2097152 || !['image/png','image/jpeg'].includes(file.type)) {
      error.value = '最多 4 张 JPG 或 PNG，每张不超过 2 MB。'
      break
    }
    photos.value.push({ file, url: URL.createObjectURL(file) })
  }
  input.value = ''
}

// 本地预览地址仅用于显示。通过序号把表单中每张新图与上传文件对应起来。
async function save() {
  if (saving.value) return
  if (!photos.value.length) { error.value = '请添加商品图'; return }
  saving.value = true
  error.value = ''
  const body = new FormData()
  let count = 0
  const images = photos.value.map(photo => {
    if (!photo.file) return photo.url
    body.append('files', photo.file)
    return 'upload:' + count++
  })
  const product = { ...form.value, images, variants: rows.value }
  body.append('product', new Blob([JSON.stringify(product)], {type:'application/json'}))
  try {
    await request('/admin/product', { method: product.contentVersion ? 'PUT' : 'POST',
      headers: {'X-Staff-Session': props.token}, body })
    modal.value?.close()
    emit('refresh', product.contentVersion ? '资料已保存，新增的配置需单独上架。' : '已保存为下架商品，核对后可前往上下架页面发布。')
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) emit('logout')
    error.value = e instanceof RequestError && e.status < 500 ? e.message : '保存结果未知，请刷新列表后核实。'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section>
    <div class="bar"><strong>商品资料 · {{ groups.length }} 款</strong>
      <ProductTypeEditor :catalog="catalog" :token="token" :busy="busy" @refresh="emit('refresh',$event)" @logout="emit('logout')" />
      <button class="primary" :disabled="busy" @click="open()">＋ 新增商品</button></div>
    <article v-for="g in groups" :key="g.model.id">
      <img :src="g.model.images[0]" loading="lazy" decoding="async" alt="">
      <div><strong>{{ g.model.name }}</strong><small>{{ g.model.brand }} · {{ g.model.id }} · {{ g.variants.length }} 个配置</small></div>
      <button :disabled="busy" @click="open(g)">编辑</button>
    </article>
    <p v-if="!groups.length">没有匹配的商品</p>
    <dialog ref="modal" @cancel="saving && $event.preventDefault()" @close="clearPhotos">
      <form @submit.prevent="save">
        <header class="bar"><strong>{{ form.contentVersion ? '编辑商品' : '新增商品' }}</strong>
          <button type="button" :disabled="saving" @click="modal?.close()">取消</button></header>
        <fieldset :disabled="saving">
          <div class="grid">
            <label>商品名称<input v-model.trim="form.name" required maxlength="200"></label>
            <label>品牌<input v-model.trim="form.brand" required maxlength="100"></label>
            <label>商品编号（SPU）<input v-model.trim="form.spuId" placeholder="如 AIR13" required maxlength="64" :disabled="!!form.contentVersion"></label>
            <label>品类<select v-model="form.category" :disabled="!!form.contentVersion"
              @change="rows.forEach(r => r.attributes = {})">
              <option v-for="c in catalog.categories" :key="c.id" :value="c.id">{{ c.label }}</option>
            </select></label>
          </div>
          <h3>商品图片</h3>
          <small>第一张作为封面，最多 4 张 JPG 或 PNG，每张不超过 2 MB。</small>
          <div class="photos">
            <div v-for="(p, i) in photos" :key="p.url">
              <img :src="p.url" alt="商品预览"><button type="button" @click="remove(i)">移除</button>
            </div>
            <label v-if="photos.length < 4" class="upload">＋ 添加图片<input type="file" accept="image/png,image/jpeg" multiple @change="select"></label>
          </div>
          <h3>销售配置</h3>
          <small>已有配置请在商品价格页改价。添加配置会复制上一组参数，请核对差异。</small>
          <div class="block" v-for="(row,i) in rows" :key="i">
            <div class="bar"><b>配置 {{ i+1 }}</b>
              <button type="button" v-if="rows.length > 1 && row.price !== undefined" @click="rows.splice(i,1)">移除配置</button></div>
            <div class="grid">
              <label>配置编号（SKU）<input v-model.trim="row.skuId" required maxlength="64" placeholder="如 AIR13-1" :disabled="row.price === undefined"></label>
              <label v-for="f in fields" :key="f.key">{{ f.label }} {{ f.unit }}
                <select v-if="f.dataType==='ENUM' || f.dataType==='BOOLEAN'" v-model="row.attributes[f.key]" :required="f.required">
                  <option value="">{{ f.required ? '请选择' : '未标注' }}</option>
                  <template v-if="f.dataType==='BOOLEAN'"><option value="true">支持</option><option value="false">不支持</option></template>
                  <option v-else v-for="v in f.options" :key="v" :value="v">{{ v }}</option>
                </select>
                <input v-else v-model.trim="row.attributes[f.key]" maxlength="200" :required="f.required"
                  :inputmode="f.dataType==='INTEGER'?'numeric':f.dataType==='NUMBER'?'decimal':'text'"
                  :placeholder="(f.required?'':'选填 ')+(f.dataType==='INTEGER'?'正整数':f.dataType==='NUMBER'?'数值':f.dataType==='CAPACITY'?'如 512GB 或 1TB':'')">
              </label>
              <template v-if="row.price !== undefined">
                <label>售价（元）<input v-model.trim="row.price" required inputmode="decimal"></label>
                <label>运费（元）<input v-model.trim="row.shipping" required inputmode="decimal"></label>
                <label>初始库存（件）<input v-model.trim="row.stock" required inputmode="numeric"></label>
              </template>
            </div>
          </div>
          <button type="button" v-if="rows.length < 32" @click="addRow">＋ 添加配置</button>
        </fieldset>
        <footer class="bar">
          <span v-if="error" role="alert">{{ error }}</span>
          <small v-else>{{ form.contentVersion ? '已有资料保存后生效，追加配置默认下架。' : '保存后需手动上架。' }}</small>
          <button class="primary" :disabled="saving">{{ saving ? '保存中…' : '保存商品' }}</button>
        </footer>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
*{box-sizing:border-box}
.bar,article,.photos{display:flex;align-items:center;gap:14px}
.bar{justify-content:space-between;padding:14px 0}
article{padding:14px 18px;background:white;border-bottom:1px solid #e5eaf1}
article div{flex:1;overflow-wrap:anywhere}
img{display:block;width:76px;height:64px;object-fit:contain}
small{display:block;color:#64748b}
button,input,select,.upload{border:1px solid #d5deeb;padding:9px 13px;border-radius:9px;background:white;color:#183250;font:inherit}
button,.upload{cursor:pointer;white-space:nowrap}
button:hover,.upload:hover{border-color:#2857dc}
button:disabled,input:disabled,select:disabled{opacity:.65;cursor:default;background:#edf0f6}
.primary{background:#2156df;color:white}
dialog{color:#182039;border:0;border-radius:18px;padding:0;width:min(780px,95vw);max-height:90dvh}
dialog::backdrop{background:#101a335e}
header,footer{position:sticky;background:white;z-index:1;margin:0 22px}
header{top:0;border-bottom:1px solid #e1e7ef;font-size:17px}
footer{bottom:0;border-top:1px solid #e1e7ef}
fieldset{border:none;padding:18px 22px;min-width:0;margin:0}
h3{margin:22px 0 4px;font-size:16px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
label{font-size:14px}
input,select{width:100%;display:block;margin-top:5px}
.photos{flex-wrap:wrap;margin-top:12px}
.photos button{font-size:13px;width:100%;border:none;padding:5px}
.upload{position:relative;overflow:hidden;color:#2156df}
.upload input{position:absolute;inset:0;opacity:0;cursor:pointer}
.block{background:#f4f7fc;border-radius:12px;margin:14px 0;padding:0 14px 14px}
[role=alert]{color:#b31d32;font-size:14px}
@media(max-width:550px){.grid{grid-template-columns:1fr}article{padding:10px;gap:8px}article img{width:50px}}
</style>
