<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Price } from '../../api/price'
import { setListing, type Target } from '../../api/listing'
import { RequestError } from '../../utils/request'
import { money } from '../../utils/product'

const props = defineProps<{
  items: Price[]
  specs: Record<string, string>
  query: string
  token: string
  busy: boolean
}>()
const emit = defineEmits<{ refresh: [message: string]; logout: [] }>()
const dialog = ref<HTMLDialogElement>()
const pending = ref<{ type: Target; id: string; name: string; version: number; status: number; note: string }>()
const submitting = ref(false)
const failure = ref('')

// 搜索只筛选款式，整款操作始终展示该款的全部配置和影响范围。
const groups = computed(() => {
  const grouped = new Map<string, Price[]>()
  for (const row of props.items) {
    if (!grouped.has(row.spuId)) grouped.set(row.spuId, [])
    grouped.get(row.spuId)!.push(row)
  }
  const term = props.query.trim().toLowerCase()
  return [...grouped.values()].filter(rows => rows.some(row =>
    [row.brand, row.name, row.spuId, row.skuId, props.specs[row.skuId]].join(' ').toLowerCase().includes(term)
  )).map(rows => ({ rows, first: rows[0], enabled: rows.filter(r => r.skuStatus === 1).length }))
})

function confirmChange(row: Price, type: Target, count: number) {
  const whole = type === 'SPU'
  const status = 1 - (whole ? row.spuStatus : row.skuStatus)
  let note = '只调整这个配置，其他配置的销售状态保持不变。'
  if (whole) {
    note = status ? '将恢复 ' + count + ' 个已开启配置，单独下架的配置继续停售。'
      : '商城将隐藏整款商品，保留所有配置的独立开关。'
    if (status && !count) note = '当前所有配置都已下架。开启整款后，仍需上架至少一个配置才能在商城展示。'
  } else if (!row.spuStatus) {
    note = '整款仍处于下架状态。此次只修改配置开关，商城仍不展示。'
  } else if (!status && count === 1) {
    note = '这是最后一个上架配置。确认后，商城会隐藏整款商品。'
  }
  pending.value = {
    type, id: whole ? row.spuId : row.skuId, name: row.name,
    version: whole ? row.spuVersion : row.skuVersion, status, note,
  }
  failure.value = ''
  dialog.value?.showModal()
}

async function submit() {
  const action = pending.value
  if (!action || submitting.value || failure.value) return
  submitting.value = true
  try {
    await setListing(props.token, action.type, action.id, action.status, action.version)
    dialog.value?.close()
    emit('refresh', action.id + (action.status ? ' 已开启上架开关' : ' 已下架'))
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) {
      dialog.value?.close()
      emit('logout')
    } else {
      failure.value = e instanceof RequestError && e.status < 500 ? e.message : '操作结果未知，请刷新后核实。'
    }
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <section v-for="{ rows, first, enabled } in groups" :key="first.spuId">
    <div class="heading">
      <div>
        <strong>{{ first.name }}</strong>
        <small>{{ first.spuId }} · {{ enabled }} / {{ rows.length }} 个配置已开启</small>
      </div>
      <span :class="{ active: first.spuStatus && enabled }">{{ !first.spuStatus ? '整款下架' : enabled ? '商城展示中' : '无上架配置' }}</span>
      <button :disabled="busy" @click="confirmChange(first, 'SPU', enabled)">{{ first.spuStatus ? '整款下架' : '整款上架' }}</button>
    </div>
    <div class="row" v-for="row in rows" :key="row.skuId">
      <div><b>{{ row.skuId }}</b><small>{{ specs[row.skuId] }}</small></div>
      <div>{{ money(row.priceFen) }}<small>{{ row.available ? '可售 ' + row.available : '缺货' }}</small></div>
      <span :class="{active: row.spuStatus && row.skuStatus}">{{ !row.skuStatus ? '已下架' : !row.spuStatus ? '整款已隐藏' : '已上架' }}</span>
      <button :disabled="busy" @click="confirmChange(row, 'SKU', enabled)">{{ row.skuStatus ? '下架配置' : '上架配置' }}</button>
    </div>
  </section>
  <p v-if="!groups.length">没有匹配的商品</p>
  <dialog ref="dialog" @cancel="submitting && $event.preventDefault()">
    <template v-if="pending">
      <h2>{{ pending.status ? '上架' : '下架' }}{{ pending.type === 'SPU' ? '整款商品' : '单个配置' }}</h2>
      <strong>{{ pending.name }}</strong>
      <small>{{ pending.id }} {{ pending.type === 'SKU' ? specs[pending.id] : '' }}</small>
      <p>{{ pending.note }}</p>
      <p v-if="failure" role="alert">{{ failure }}</p>
      <footer>
        <button :disabled="submitting" @click="dialog?.close()">取消</button>
        <button class="primary" v-if="failure" @click="dialog?.close(); emit('refresh', '')">刷新列表</button>
        <button class="primary" v-else :disabled="submitting" @click="submit">{{ submitting ? '保存中…' : pending.status ? '确认上架' : '确认下架' }}</button>
      </footer>
    </template>
  </dialog>
</template>

<style scoped>
section,dialog{background:white;border:1px solid #e2e7f0;border-radius:16px;color:inherit}
section{margin-bottom:18px;overflow:hidden}
.heading,.row,footer{display:flex;align-items:center;gap:20px;padding:15px 20px}
.heading{background:#eaf0fc}.heading strong{font-size:18px}
.row{border-top:1px solid #edf0f6}
.row div:first-child,.heading div{flex:1}
.row div:nth-child(2){width:110px}
small{display:block;color:#67748c;margin-top:4px}
span{color:#68748b;font-size:14px;min-width:90px}
.active{color:#077650}
button{background:white;color:#164bce;border:1px solid #d3dcea;border-radius:9px;font:inherit;padding:8px 12px;cursor:pointer}
button:hover{border-color:currentColor}
button:disabled{opacity:.5}
.primary{background:#2455e5;color:white}
dialog{width:min(430px,90%);padding:25px;box-sizing:border-box}
dialog::backdrop{background:#10183369}
h2{margin-top:0}
footer{justify-content:flex-end;padding:8px 0 0}
[role=alert]{color:#b32f22}
@media(max-width:680px){.row,.heading{flex-wrap:wrap;gap:8px;padding:14px}.row div:first-child,.heading div{flex:1 0 100%}.row div:nth-child(2){width:auto;flex:1}button{padding:7px;font-size:13px}span{min-width:auto}.heading span{flex:1}}
</style>
