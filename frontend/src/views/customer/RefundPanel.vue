<script setup lang="ts">
import { useAssistant } from '../assistant/assistant'
const ask = useAssistant()
import { computed, ref } from 'vue'
import RefundApplication from './RefundApplication.vue'
import { labels, submitRefund, refundOptions, type RefundOptions, type Refund } from '../../api/refunds'
import type { Order } from '../../api/orders'
import { money } from '../../utils/product'

const props = defineProps<{ order: Order; cases: Refund[] }>()
const emit = defineEmits(['refresh'])
const options = ref<RefundOptions>()
const busy = ref(false)
const error = ref('')
const available = computed(() => ['PAID', 'DELIVERED', 'COMPLETED'].includes(props.order.status ?? ''))

async function start() {
  if (!props.order.orderId || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await refundOptions(props.order.orderId)
    if (result.mode === 'WHOLE' || result.mode === 'RETURN') options.value = result
    else error.value = result.mode === 'NONE' ? '当前没有可申请售后的商品。' : '无法核实收款记录，请联系客服。'
  } catch {
    error.value = '暂时无法核实，请刷新订单。'
  } finally {
    busy.value = false
  }
}

function finish(uncertain = false) {
  options.value = undefined
  error.value = uncertain ? '未能确认提交结果，请核对最新订单和售后记录。' : ''
  emit('refresh')
}

async function send(row: Refund, action = 'return') {
  if (busy.value) return
  busy.value = true
  try {
    await submitRefund(row.orderId + '/' + row.refundId + '/' + action, {})
    finish()
  } catch {
    finish(true)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div v-for="r in cases" :key="r.refundId" class="case">
    <button class="ask-context" @click="ask($event, {kind:'refund',order_id:r.orderId,label:'售后 · 订单尾号 '+r.orderId.slice(-8)})">✦ 咨询售后</button>
    <strong>{{ labels[r.status] }} · {{ r.exchange ? '同款换货' : money(r.amountFen) }}</strong>
    <p>{{ r.skuId ? order.items.find(i => i.skuId === r.skuId)?.name + ' × ' + r.quantity : '整单退款' }} · {{ r.reason }}</p>
    <small v-if="r.returnNo">模拟退货运单 {{ r.returnNo }}</small>
    <small v-if="r.receipt">模拟退款回执 {{ r.receipt }}</small>
    <small v-if="r.replacementNo">模拟补发单 {{ r.replacementNo }}</small>
    <button v-if="r.exchange && ['REVIEW','WAIT_RETURN'].includes(r.status)" :disabled="busy" @click="send(r,'withdraw')">撤销换货</button>
    <button v-if="r.status === 'RESHIPPED'" :disabled="busy" @click="send(r,'confirm')">确认已收到补发商品</button>
    <button v-if="r.status === 'WAIT_RETURN'" :disabled="busy" @click="send(r)">模拟寄回</button>
  </div>
  <template v-if="available">
    <button v-if="!options" :disabled="busy" @click="start">{{ order.status === 'PAID' ? '申请整单退款' : '退货或换货' }}</button>
    <RefundApplication v-else :options="options" @submitted="finish()" @cancel="options = undefined" @uncertain="finish(true)" />
  </template>
  <p v-if="error" role="alert">{{ error }}</p>
</template>

<style scoped>
.case{margin-top:14px;padding:14px;background:#f5f8fd;border-radius:12px;overflow-wrap:anywhere}
p,small{display:block;color:#576883;margin:6px 0}
button{color:var(--blue);margin:10px 16px 0 0;font-weight:600}
button:disabled{opacity:.5}
[role=alert]{color:#b42727}
</style>
