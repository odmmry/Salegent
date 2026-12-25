<script setup lang="ts">
import InquiryPanel from './InquiryPanel.vue'
import { onMounted, ref } from 'vue'
import { labels, listRefunds, reviewRefund, type Decision, type Refund } from '../../api/refunds'
import { RequestError } from '../../utils/request'
import { money } from '../../utils/product'

const props = defineProps<{ token: string; canReview: boolean; canReceive: boolean }>()
const emit = defineEmits(['logout'])
const rows = ref<Refund[]>([])
const busy = ref(false)
const error = ref('')
const confirm = ref<{id: string; action: Decision}>()
const actions = { APPROVE: '通过申请', REJECT: '驳回申请', RECEIVE: '验收', RESHIP: '补发新品' }

async function update(r?: Refund, action?: Decision) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  confirm.value = undefined
  try {
    if (r && action) await reviewRefund(props.token, r, action)
    rows.value = await listRefunds(props.token)
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) emit('logout')
    else error.value = e instanceof Error ? e.message : '操作结果未知，请刷新售后'
  } finally {
    busy.value = false
  }
}
onMounted(() => update())
</script>

<template>
  <InquiryPanel v-if="canReview" :token="token" @logout="emit('logout')" />
  <button :disabled="busy" @click="update()">刷新售后</button>
  <p v-if="error" role="alert">{{ error }}</p>
  <p v-else-if="!busy && !rows.length">暂无售后申请</p>
  <article v-for="r in rows" :key="r.refundId">
    <header><strong>{{ labels[r.status] }}</strong><b>{{ r.exchange ? '同款换货' : money(r.amountFen) }}</b></header>
    <p>{{ r.skuId ? r.skuId + ' × ' + r.quantity : '打包前整单退款' }} · {{ r.reason }}</p>
    <small>订单号 {{ r.orderId }}</small>
    <small>售后单 {{ r.refundId }}</small>
    <small v-if="r.returnNo">模拟退货运单 {{ r.returnNo }}</small>
    <small v-if="r.replacementNo">补发单 {{ r.replacementNo }}</small>
    <small v-if="r.receipt">模拟退款回执 {{ r.receipt }}</small>
    <template v-if="confirm && confirm.id === r.refundId">
      <p v-if="confirm.action === 'RESHIP'">确认用预留库存发出同配置新品并生成模拟运单？</p>
      <p v-else-if="confirm.action === 'RECEIVE' && r.exchange">旧件将单独隔离，等待补发新品。</p>
      <p v-else-if="confirm.action === 'APPROVE' && r.exchange">将预留同配置新品，等待顾客寄回旧件。</p>
      <p v-else-if="confirm.action === 'RECEIVE'">请确认已收货且可重新销售。确认后库存将增加，并发起模拟退款。</p>
      <p v-else-if="confirm.action === 'APPROVE'">{{ r.skuId ? '通过后等待买家寄回。' : '通过后将立即发起整单模拟退款。' }}</p>
      <p v-else>驳回后本次申请结束。</p>
      <button @click="confirm = undefined">取消</button>
      <button @click="update(r, confirm.action)">确认{{ actions[confirm.action] }}</button>
    </template>
    <template v-else-if="canReview && r.status === 'REVIEW'">
      <button :disabled="busy" @click="confirm = {id:r.refundId, action:'REJECT'}">驳回申请</button>
      <button :disabled="busy" @click="confirm = {id:r.refundId, action:'APPROVE'}">通过申请</button>
    </template>
    <button v-else-if="canReceive && r.status === 'RETURNING'" :disabled="busy" @click="confirm = {id:r.refundId, action:'RECEIVE'}">{{ r.exchange ? '验收并隔离' : '验收入库' }}</button>
    <button v-else-if="canReceive && r.status === 'WAIT_RESHIP'" :disabled="busy" @click="confirm = {id:r.refundId, action:'RESHIP'}">补发新品</button>
  </article>
</template>

<style scoped>
article{background:white;border:1px solid #e2e7f0;border-radius:16px;padding:20px;margin:15px 0;overflow-wrap:anywhere}
header{display:flex;justify-content:space-between;gap:12px}
small{display:block;color:#58677e;margin-top:6px}
button{padding:9px 15px;border:1px solid #d8e0f1;border-radius:10px;color:var(--blue);margin:14px 10px 0 0;background:white}
article button:last-child{color:white;background:var(--blue)}
[role=alert]{color:#b42727}
</style>
