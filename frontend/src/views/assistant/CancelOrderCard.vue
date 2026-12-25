<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { myOrders, cancelOrder, type Order } from '../../api/orders'
import { useAccount } from '../../stores/account'
import { money } from '../../utils/product'

const props=defineProps<{target:string; disabled:boolean; expired?:boolean}>()
const emit=defineEmits(['orders'])
const account=useAccount()
const owner=account.customer?.id
const row=ref<Order>()
const busy=ref(false)
const message=ref('正在核对订单…')

onMounted(async()=>{
  try {
    const current=(await myOrders()).find(o=>o.orderId===props.target)
    if (owner!==account.customer?.id) return
    if (current?.status==='PENDING_PAYMENT') {
      row.value=current
      message.value=''
    } else message.value='这笔订单当前不可取消。'
  } catch { message.value='暂时无法获取订单，请到我的订单核对。' }
})

async function submit(){
  if (!row.value || !owner || owner!==account.customer?.id || props.disabled || props.expired || busy.value || message.value) return
  busy.value=true
  try {
    const result=await cancelOrder(props.target)
    message.value=result.status==='CLOSED'?'订单已关闭。':'请核对最新状态。'
  } catch {
    message.value='暂时无法确认是否取消，请到我的订单核实最新状态。'
  } finally { busy.value=false }
}
</script>

<template>
  <div class="cancel">
    <template v-if="row && !message && !expired">
      <p v-for="line in row.items" :key="line.skuId">{{line.name}} · {{line.specs}} × {{line.quantity}}</p>
      <b>待付 {{money(row.totalFen)}}</b>
      <button :disabled="disabled || busy" @click="submit">确认取消订单</button>
      <button :disabled="busy" @click="message='已放弃本次取消操作。'">保留订单</button>
    </template>
    <template v-else>{{message || '旧确认已失效，请重新核对。'}} <button @click="emit('orders')">我的订单</button></template>
  </div>
</template>
<style scoped>
.cancel{font-size:14px;margin-top:10px;border-top:1px solid #e1e7ee;padding-top:10px}
p{margin:5px 0}
button{display:block;margin-top:8px;padding:10px;width:100%;color:var(--blue);background:#eff4ff;border-radius:10px}
b+button{color:#a32a24;background:#fff1ee}
</style>
