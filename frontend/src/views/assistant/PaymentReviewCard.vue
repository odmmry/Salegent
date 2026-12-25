<script setup lang="ts">
import { ref } from 'vue'
import { openInquiry, verdictLabels, type PaymentReview, type Ticket } from '../../api/paymentInquiry'
import { money } from '../../utils/product'

const props = defineProps<{ review: PaymentReview; disabled: boolean; expired?: boolean }>()
const emit = defineEmits<{ created:[ticket:Ticket] }>()
const confirming = ref(false)
const busy = ref(false)
const uncertain = ref(false)

async function submit() {
  if (busy.value || props.disabled || props.expired || props.review.ticket || !confirming.value) return
  busy.value = true
  try {
    emit('created', await openInquiry(props.review.orderId))
  } catch {
    uncertain.value = true
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="statement" aria-label="扣款核查">
    <header>扣款核查 <span>{{ verdictLabels[review.verdict] }}</span></header>
    <dl>
      <dt>商城支付尝试</dt><dd>{{ review.attempts }} 次 · 成功 {{ review.recorded }} 笔</dd>
      <dt>平台收款合计</dt><dd>{{ review.grossFen == null ? '尚未核实' : money(review.grossFen) }}</dd>
      <template v-if="review.excessFen">
        <dt>超额收款（退款前）</dt><dd class="excess">{{ money(review.excessFen) }}</dd>
      </template>
    </dl>
    <div v-if="review.ticket" role="status">
      <strong>核查工单 · {{ review.ticket.ticketId.slice(-8) }}</strong>
      <p v-if="review.ticket.reply">客服答复 · {{ review.ticket.reply }}</p>
      <p v-else>已受理，等待客服答复。可随时问我这笔核查的进度。</p>
    </div>
    <p v-else-if="expired">历史核查结果，如需提交工单请重新核查。</p>
    <p v-else-if="uncertain" role="alert">未能确认提交结果，请重新查询这笔订单的核查进度。</p>
    <template v-else-if="confirming">
      <p>将订单尾号 {{ review.orderId.slice(-8) }} 和最新核账结果交给客服。不会发起退款或取消订单。</p>
      <div class="actions">
        <button :disabled="disabled || busy" @click="confirming=false">取消</button>
        <button class="primary" :disabled="disabled || busy" @click="submit">{{ busy ? '正在提交…' : '确认提交工单' }}</button>
      </div>
    </template>
    <button v-else :disabled="disabled" @click="confirming=true">申请人工核查</button>
  </section>
</template>

<style scoped>
.statement{margin-top:14px;padding:14px;border:1px solid #dae2f1;border-radius:14px;white-space:normal;font-size:14px;color:#16233c;font-variant-numeric:tabular-nums}
header,.actions{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
header{font-weight:650}
header span{padding:3px 9px;background:#edf3ff;border-radius:12px;font-size:12px;color:#194ab9}
dl{display:grid;grid-template-columns:auto 1fr;gap:6px;margin:12px 0;padding-bottom:12px;border-bottom:1px solid #e2e9f3}
dt,p{color:#53627b}
dd{text-align:right;margin:0;font-weight:600}
.excess{color:#ad4a00}
p{margin:6px 0;white-space:pre-line;overflow-wrap:anywhere}
button{padding:9px 12px;border-radius:9px;background:#eef3ff;color:var(--blue);font-weight:600}
.primary{background:var(--blue);color:white;flex:1}
button:disabled{opacity:.5}
</style>
