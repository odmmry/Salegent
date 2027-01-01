<script setup lang="ts">
import { useAssistant } from '../assistant/assistant'
const ask = useAssistant()
import { onMounted, onUnmounted, ref, computed } from 'vue'
import { preview, confirmOrder, lookupProposal, discardProposal, cancelOrder, myOrders, pay, type Scenario, type Order } from '../../api/orders'
import RefundPanel from './RefundPanel.vue'
import { myRefunds, type Refund } from '../../api/refunds'
import ShipmentTimeline from '../../components/ShipmentTimeline.vue'
import { shipmentLabels } from '../../api/orders'
import { useAccount } from '../../stores/account'
import { useCart } from '../../stores/cart'
import { useCheckout } from '../../stores/checkout'
import { useCatalog } from '../../stores/product'
import { RequestError } from '../../utils/request'
import { money } from '../../utils/product'

const props = defineProps<{ mode: 'checkout' | 'orders' | 'recover' }>()
const emit = defineEmits(['back'])
const account = useAccount()
const cart = useCart()
const checkout = useCheckout()
const shop = useCatalog()
const owner = account.customer?.id
const pending = ref(false)
const refunds = ref<Refund[]>([])
const refundUnavailable = ref(false)
const orders = ref<Order[]>([])
const error = ref('')
const message = ref('')
const confirmCancel = ref('')
const cashier = ref('')
const scenario = ref<Scenario>('SUCCESS')
const requestId = ref('')
const draft = computed(() => orders.value[0]?.orderId === null)
const reviewed = ref(false)
const previewVersion = ref(cart.version)
const expired = computed(() => previewVersion.value !== cart.version)
const now = ref(Date.now() / 1000)
const format = (seconds: number) => new Date(seconds * 1000).toLocaleString('zh-CN', { hour12: false })
const timer = window.setInterval(() => { now.value = Date.now() / 1000 }, 1000)
// 仅核实中的订单需要自动刷新。页面关闭后，服务端仍会主动查单。
let refreshing = false
const polling = window.setInterval(async () => {
  if (pending.value || refreshing || !orders.value.some(o => o.status === 'PAYMENT_VERIFYING')) return
  refreshing = true
  try {
    const latest = await myOrders()
    if (pending.value || owner !== account.customer?.id) return
    orders.value = orders.value.map(o => o.status === 'PAYMENT_VERIFYING'
      ? latest.find(row => row.orderId === o.orderId) ?? o : o)
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) await account.restore()
    else error.value = '暂时无法获取付款状态，请稍后刷新订单。'
  } finally {
    refreshing = false
  }
}, 2000)
let disposed = false
onUnmounted(() => { disposed = true; clearInterval(timer); clearInterval(polling) })

// 订单核对已成功时，售后接口单独失败不能把订单恢复成“结果未知”。
async function loadRefunds() {
  try {
    refunds.value = await myRefunds()
    refundUnavailable.value = false
  } catch (e) {
    refundUnavailable.value = true
    if (e instanceof RequestError && e.status === 401) await account.restore()
  }
}

function openCashier(id: string) {
  cashier.value = id
  requestId.value = crypto.randomUUID()
  scenario.value = 'SUCCESS'
  confirmCancel.value = error.value = message.value = ''
}

async function submitPayment(order: Order) {
  if (pending.value || !order.orderId || account.customer?.id !== owner) return
  pending.value = true
  error.value = message.value = ''
  try {
    await pay(order.orderId, requestId.value, scenario.value)
    order.status = 'PAYMENT_VERIFYING'
    cashier.value = ''
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) await account.restore()
    error.value = e instanceof RequestError && e.status < 500 ? e.message : '付款结果未知，请刷新我的订单核对。'
  } finally {
    pending.value = false
  }
}
onMounted(() => {
  if (props.mode === 'recover' && checkout.pendingId) return run('lookup', checkout.pendingId)
  return run(props.mode === 'checkout' ? 'preview' : 'history')
})

// 核对只读。确认单仍有效时，由用户选择重试同一编号或使它失效。
async function run(action: 'preview' | 'history' | 'confirm' | 'cancel' | 'lookup' | 'discard', id = '') {
  if (pending.value || account.customer?.id !== owner) return
  if (action === 'confirm' && expired.value) return
  if (action === 'preview' || action === 'lookup') previewVersion.value = cart.version
  pending.value = true
  reviewed.value = false
  error.value = message.value = ''
  try {
    if (action === 'lookup') {
      const result = await lookupProposal(id)
      if (disposed || owner !== account.customer?.id) return
      orders.value = [result]
      if (result.orderId) {
        checkout.finish(id)
        message.value = '已找回上次提交的订单，请查看当前状态。'
        await Promise.all([cart.run(), shop.load(true)])
        if (result.transactionId) await loadRefunds()
      } else {
        reviewed.value = true
        message.value = '暂未查到订单。以下是上次确认的商品，重试会重新核价和检查库存。'
      }
    } else if (action === 'discard') {
      await discardProposal(id)
      if (owner !== account.customer?.id) return
      checkout.finish(id)
      emit('back')
    } else if (action === 'history') {
      orders.value = await myOrders()
      await loadRefunds()
      cashier.value = confirmCancel.value = ''
    }
    else if (action === 'preview') orders.value = [await preview()]
    else {
      const result = action === 'confirm' ? await confirmOrder(id) : await cancelOrder(id)
      if (owner !== account.customer?.id) return
      orders.value = action === 'confirm' ? [result] : orders.value.map(o => o.orderId === id ? result : o)
      confirmCancel.value = ''
      message.value = result.status === 'CLOSED' ? '订单已关闭，预占已释放。'
        : result.status === 'PENDING_PAYMENT' ? '订单已创建，已为你预留库存。' : '已找回订单，请查看当前状态。'
      if (action === 'cancel') await Promise.all([cart.run(), shop.load(true)])
      else await shop.load(true)
    }
  } catch (e) {
    if (disposed || owner !== account.customer?.id) return
    if (e instanceof RequestError && e.status === 401) await account.restore()
    if (['confirm', 'lookup', 'discard'].includes(action)) {
      orders.value = []
      // 放弃时遇到 409 表示提交已先完成，必须保留编号继续核对。
      if (e instanceof RequestError && (e.status === 404 || (action === 'lookup' && e.status === 409)))
        checkout.finish(id)
    }
    error.value = e instanceof RequestError && e.status < 500 ? e.message
      : checkout.pendingId ? '暂时无法确认下单结果，请核对后再操作。' : '请求结果未知，请查看我的订单核对，或重试当前操作。'
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <div class="orders">
    <div class="bar">
      <button :disabled="pending" @click="emit('back')"><span aria-hidden="true">‹</span>返回购物车</button>
      <button :disabled="pending" @click="run('history')">{{ draft ? '我的订单' : '刷新订单' }}</button>
    </div>
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="pending">正在处理…</p>
    <button v-else-if="checkout.pendingId && !reviewed" class="primary" @click="run('lookup', checkout.pendingId)">核对上次下单结果</button>
    <p v-else-if="!orders.length && !error" class="empty">还没有订单</p>
    <section v-for="order in orders" :key="order.proposalId">
      <div class="bar">
        <b>{{ !order.orderId ? '核对商品与金额' : order.status === 'CLOSED' ?
          (order.closeReason === 'TIMEOUT' ? '超时关闭' : '已取消') :
          order.status === 'AFTER_SALE' ? '售后中 · 暂停发货' :
          order.status === 'REFUNDED' ? '已全额退款' :
          order.status === 'PAYMENT_VERIFYING' ? '付款核实中' :
          order.status && order.status !== 'PENDING_PAYMENT' ? shipmentLabels[order.status] : '待付款' }}</b>
        <small v-if="order.createdAt">{{ format(order.createdAt) }}</small>
      </div>
      <button class="ask-context" v-if="order.orderId" @click="ask($event, {kind:'order',order_id:order.orderId,label:'订单尾号 '+order.orderId.slice(-8)})">✦ 咨询此订单</button>
      <small v-if="order.orderId">订单号 {{ order.orderId }}</small>
      <article v-for="item in order.items" :key="item.skuId">
        <img :src="item.image" alt="">
        <div><strong>{{ item.name }}</strong><small>{{ item.specs }}</small>
          <div>{{ money(item.unitFen) }} × {{ item.quantity }}</div>
        </div>
      </article>
      <div class="amount">合计 {{ money(order.totalFen) }} <small>含运费</small></div>
      <template v-if="!order.orderId">
        <p>仅提交以上商品。确认后请在 15 分钟内完成模拟付款。不会扣取真实资金。</p>
        <small>请在 {{ format(order.expiresAt) }} 前确认</small>
        <p v-if="expired && !pending" role="alert">购物车已变更，当前确认单已停用。{{ reviewed ? '请先核对原订单或放弃本次结算。' : '请返回购物车重新核对。' }}</p>
        <button v-else class="primary" :disabled="pending" @click="run('confirm', order.proposalId)">{{ reviewed ? '用原确认单重试' : '确认下单' }}</button>
        <button v-if="reviewed" class="abandon" :disabled="pending" @click="run('discard', order.proposalId)">放弃本次结算，保留购物车</button>
      </template>
      <template v-else-if="order.status === 'PENDING_PAYMENT' && order.deadline">
        <p>{{ now < order.deadline ? '付款截止 ' + format(order.deadline) : '已到付款截止时间，等待系统关闭，请刷新订单。' }}</p>
        <p v-if="order.hadFailure && now < order.deadline" role="alert">上次模拟付款被拒，未扣款。可以重新付款。</p>
        <div v-if="cashier === order.orderId && now < order.deadline" class="cashier">
          <div class="bar"><b>模拟收银台</b><button :disabled="pending" @click="cashier = ''">收起</button></div>
          <p>仅供本地演练，不会扣取真实资金。</p>
          <label>支付场景
            <select v-model="scenario" :disabled="pending">
              <option value="SUCCESS">正常付款</option>
              <option value="DECLINE">银行拒付</option>
              <option value="DELAYED">延迟 15 秒到账</option>
              <option value="DUPLICATE">重复通知</option>
              <option value="DROP_RESPONSE">平台受理后断开连接</option>
              <option value="LOST">通知丢失，等待主动查单</option>
            </select>
          </label>
          <button class="primary" :disabled="pending" @click="submitPayment(order)">确认模拟付款 {{ money(order.totalFen) }}</button>
        </div>
        <div v-else-if="confirmCancel === order.orderId" class="bar">
          <span>取消后会释放库存</span>
          <button :disabled="pending" @click="confirmCancel = ''">保留</button>
          <button class="danger" :disabled="pending" @click="run('cancel', order.orderId)">确认取消</button>
        </div>
        <div v-else class="bar">
          <button class="cancel" :disabled="pending" @click="confirmCancel = order.orderId">取消订单</button>
          <button v-if="now < order.deadline" class="primary pay" :disabled="pending" @click="openCashier(order.orderId)">去付款</button>
        </div>
      </template>
      <p v-else-if="order.status === 'PAYMENT_VERIFYING'" role="status">正在核实付款结果，库存已保留，请勿重复付款。页面会自动更新。</p>
      <template v-else-if="order.transactionId">
        <ShipmentTimeline :order="order" />
        <small>模拟交易号 {{ order.transactionId }}</small>
        <p v-if="refundUnavailable" role="alert">暂时无法获取售后记录，请刷新订单后再操作。</p>
        <RefundPanel v-else :order="order" :cases="refunds.filter(r => r.orderId === order.orderId)"
          @refresh="run('history')" />
      </template>
    </section>
  </div>
</template>

<style scoped>
.orders{overflow:auto;padding:0 0 18px;font-size:14px;overflow-wrap:anywhere}
.bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.bar button,[role=status]{color:var(--blue)}
section{border:1px solid var(--line);border-radius:14px;padding:18px;margin:16px 0 0}
section b{font-size:17px}
article{display:grid;grid-template-columns:72px 1fr;gap:14px;border-top:1px solid var(--line);padding:15px 0;margin-top:12px}
img{width:100%;height:70px;object-fit:contain}
small{display:block;color:var(--muted);margin:5px 0}
.amount{font-size:18px;font-weight:650;text-align:right}
.amount small{display:inline;font-size:13px;font-weight:400}
.primary,.cancel,.danger{border-radius:10px;padding:10px 16px}
.primary{width:100%;color:white;background:var(--blue);margin-top:14px}
.abandon{display:block;margin:14px auto 0;color:var(--muted)}
.cashier{padding:16px;background:#f4f7fc;border-radius:12px}
.cashier select{display:block;padding:10px;width:100%;background:white;border:1px solid var(--line);border-radius:8px;margin-top:6px}
.bar .pay{width:auto;margin:0;color:white}
.cancel{border:1px solid var(--line);margin-left:auto}
p{color:#58677e}
[role=alert],.bar .danger{color:#b42727}
.danger{background:#fff1f1}
button:disabled{opacity:.5}
</style>
