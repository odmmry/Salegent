<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { listInquiries, replyInquiry, verdictLabels } from '../../api/paymentInquiry'
import { RequestError } from '../../utils/request'
import { money } from '../../utils/product'

const props = defineProps<{token:string}>()
const emit = defineEmits(['logout'])
const rows = ref<Awaited<ReturnType<typeof listInquiries>>>([])
const drafts = ref<Record<string,string>>({})
const busy = ref(false)
const error = ref('')

async function update(id?: string) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (id && drafts.value[id]?.trim()) await replyInquiry(props.token,id,drafts.value[id].trim())
    rows.value = await listInquiries(props.token)
  } catch(e) {
    if (e instanceof RequestError && e.status === 401) emit('logout')
    else error.value = e instanceof Error ? e.message : '请刷新核查工单'
  } finally {
    busy.value = false
  }
}
onMounted(() => update())
</script>

<template>
  <section>
    <header><b>扣款核查工单</b><button :disabled="busy" @click="update()">刷新工单</button></header>
    <p role="alert" v-if="error">{{ error }}</p>
    <p v-else-if="!busy && !rows.length">暂无扣款核查工单</p>
    <details v-for="r in rows" :key="r.ticketId">
      <summary>{{ r.reply ? '已答复' : '待核查' }} · 订单尾号 {{ r.orderId.slice(-8) }} · {{ verdictLabels[r.review.verdict] }}</summary>
      <p>工单 {{ r.ticketId }} · {{ new Date(r.createdAt * 1000).toLocaleString() }}</p>
      <p>订单 {{ r.orderId }}</p>
      <p>提交时应付 {{ money(r.review.dueFen) }} · 商城尝试 {{ r.review.attempts }} 次，成功 {{ r.review.recorded }} 笔</p>
      <p v-if="r.review.grossFen != null">平台收款 {{ r.review.charges }} 笔，共 {{ money(r.review.grossFen) }} · 超额 {{ money(r.review.excessFen ?? 0) }}（退款前）</p>
      <p>已退款 {{ money(r.review.refundedFen) }} · 售后申请中 {{ money(r.review.pendingRefundFen) }}</p>
      <p v-if="r.reply">客服答复 · {{ r.reply }}</p>
      <form v-else @submit.prevent="update(r.ticketId)">
        <label>答复顾客（仅一次，不触发资金操作）
          <textarea maxlength="400" required v-model="drafts[r.ticketId]" placeholder="填写核实结果或下一步处理建议"></textarea>
        </label>
        <button :disabled="busy || !drafts[r.ticketId]?.trim()">发送答复</button>
      </form>
    </details>
  </section>
</template>

<style scoped>
section{margin:18px 0;padding:18px;border:1px solid #dde5ef;border-radius:14px;background:white;overflow-wrap:anywhere}
header{display:flex;justify-content:space-between;align-items:center}
details{border-top:1px solid #dde5ef;margin-top:12px;padding-top:12px}
summary{cursor:pointer;font-weight:600}
p,label{font-size:14px;color:#52627b;line-height:1.6}
button{background:#eef3ff;color:var(--blue);padding:9px 14px;border-radius:10px}
button:disabled{opacity:.5}
textarea{width:100%;display:block;box-sizing:border-box;padding:12px;margin:8px 0;border-radius:10px;border:1px solid #d2dbe8;font:inherit}
</style>
