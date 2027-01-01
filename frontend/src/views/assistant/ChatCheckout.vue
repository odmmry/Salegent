<script setup lang="ts">
/** 用户点核对后才创建 Java 确认单。未知结果复用原确认单，绝不重建订单重试。 */
import { ref, computed, onUnmounted } from 'vue'
import { preview, confirmOrder, type Order } from '../../api/orders'
import { RequestError } from '../../utils/request'
import { money } from '../../utils/product'
import { useCheckout } from '../../stores/checkout'
import { useCart } from '../../stores/cart'
import { useAccount } from '../../stores/account'

const props = defineProps<{disabled:boolean; expired?:boolean}>()
const emit = defineEmits(['orders','recover','alternatives','working'])
const account = useAccount()
const owner = account.customer?.id
const cart = useCart()
const checkout = useCheckout()
const order = ref<Order>()
const previewVersion = ref(cart.version)
const stale = computed(() => !!order.value && previewVersion.value !== cart.version)
const previousTotal = ref<number>()
const state = ref<'start'|'review'|'unknown'|'changed'|'done'>('start')
const busy = ref(false)
const error = ref('')
let disposed = false
onUnmounted(()=>{ disposed=true })

async function execute(){
  if (!owner || owner!==account.customer?.id || props.disabled || props.expired || busy.value || state.value==='done') return
  if (stale.value) {
    previousTotal.value = order.value?.totalFen
    order.value = undefined
  }
  const target = order.value?.proposalId
  if (!target) previewVersion.value = cart.version
  busy.value=true
  emit('working', true)
  error.value=''
  try {
    const row = target ? await confirmOrder(target) : await preview()
    if (disposed || owner!==account.customer?.id) return
    order.value=row
    state.value=row.orderId ? 'done':'review'
  } catch(e) {
    if (e instanceof RequestError && e.status===401) await account.restore()
    else if (e instanceof RequestError && [404,409].includes(e.status)) {
      if (order.value) previousTotal.value = order.value.totalFen
      state.value='changed'
      order.value=undefined
      error.value=e.message
    } else {
      state.value=target?'unknown':'start'
      error.value=target?'提交结果待确认，请用原确认单重试或查看我的订单。':'暂时无法生成确认单。'
    }
  } finally {
    busy.value=false
    if (!disposed) emit('working',false)
  }
}
</script>
<template>
  <section class="checkout">
    <template v-if="state==='done'">
      订单尾号 {{order?.orderId?.slice(-8)}} · {{order?.status==='PENDING_PAYMENT'?'待付款':'已获取订单记录'}}
      <button @click="emit('orders')">查看订单与收银台</button>
    </template>
    <template v-else-if="checkout.pendingId && !busy">
      <strong>上次下单结果待核对</strong>
      <p>先查看原确认单，避免重复下单。核对不会自动提交或付款。</p>
      <button :disabled="disabled" @click="emit('recover')">核对上次下单结果</button>
    </template>
    <template v-else-if="expired">旧确认已失效，请重新核对购物车。</template>
    <template v-else-if="stale && !busy">
      <p role="alert">购物车已变更，请重新核对商品和金额。</p>
      <button :disabled="disabled" @click="execute">重新核对购物车</button>
    </template>
    <template v-else>
      <template v-if="order">
        <strong>核对本次结算 · 仅包含可购买商品</strong>
        <div v-for="line in order.items" :key="line.skuId">
          {{ line.name }} × {{ line.quantity }}<br>{{line.specs}} · {{money(line.unitFen * line.quantity)}}
        </div>
        <p>含运费合计 <b>{{money(order.totalFen)}}</b> · 模拟配送</p>
        <p v-if="previousTotal != null && previousTotal !== order.totalFen" role="status" class="change">
          上次合计 {{ money(previousTotal) }}，本次{{ order.totalFen > previousTotal ? '增加' : '减少' }}
          {{ money(Math.abs(order.totalFen - previousTotal)) }}。请重新核对商品和数量。
        </p>
        <small>确认单有效期 5 分钟。创建订单会预占库存，仍需另行付款。</small>
      </template>
      <p v-if="error" role="alert">{{error}}</p>
      <button :disabled="disabled || busy" @click="execute">{{ busy?'请稍候…':state==='unknown'?'用原确认单重试':order?'确认创建订单':'核对购物车并结算' }}</button>
      <button v-if="state==='changed'" class="more" :disabled="disabled || busy" @click="emit('alternatives')">按原需求找替代商品</button>
      <button v-if="state==='unknown'" class="more" @click="emit('orders')">查看我的订单</button>
    </template>
  </section>
</template>
<style scoped>
.checkout{margin-top:10px;white-space:normal;font-size:14px}
div{padding:8px 0;border-bottom:1px solid #dee5f3;color:#405270}
p{margin:8px 0}.change{padding:10px;border-radius:8px;background:#fff5e6;color:#854300}small{color:#596982}
button{margin-top:8px;width:100%;border-radius:10px;background:var(--blue);color:white;padding:10px}
button:disabled{opacity:.5}.more{background:#edf2ff;color:var(--blue)}
</style>
