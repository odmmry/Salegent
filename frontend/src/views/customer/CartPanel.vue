<script setup lang="ts">
import { useAssistant } from '../assistant/assistant'
const ask = useAssistant()
import { ref, nextTick, watch } from 'vue'
import { useCart } from '../../stores/cart'
import { useAccount } from '../../stores/account'
import { useCheckout } from '../../stores/checkout'
import { money } from '../../utils/product'

import OrderPanel from './OrderPanel.vue'

const mode = ref<'cart' | 'checkout' | 'orders' | 'recover'>('cart')
function back() {
  mode.value = 'cart'
  cart.run()
}

const emit = defineEmits(['login'])
const account = useAccount()
const cart = useCart()
const checkout = useCheckout()
const visible = ref(false)
const dialog = ref<HTMLDialogElement>()

async function open(refresh = true, history = false, recover = false) {
  if (!account.customer) return emit('login')
  mode.value = recover ? 'recover' : history ? 'orders' : 'cart'
  visible.value = true
  if (refresh) cart.run()
  await nextTick()
  dialog.value?.showModal()
}
watch(() => account.customer?.id, async id => {
  dialog.value?.close()
  visible.value = false
  if (id && checkout.pendingId) {
    await nextTick()
    if (id === account.customer?.id && checkout.pendingId) await open(true, false, true)
  }
}, { immediate: true })
defineExpose({open})
</script>

<template>
  <button class="cart-button" aria-label="购物车" v-if="account.enabled" @click="open()">
    <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M2 3h3l3 13h11l3-9H6"/><circle cx="9" cy="20" r="1"/><circle cx="18" cy="20" r="1"/>
    </svg>
    <span>购物车</span><b v-if="cart.data?.count">{{ cart.data.count }}</b>
  </button>
  <Teleport to="body">
    <dialog v-if="visible" ref="dialog" aria-label="购物车" @close="visible = false" @click.self="dialog?.close()">
      <section>
        <div class="top"><h2>{{ mode === 'cart' ? '购物车' : '订单' }}</h2>
          <button v-if="mode === 'cart'" class="history" @click="mode = 'orders'">我的订单</button>
          <button v-if="mode === 'cart'" :disabled="cart.busy" @click="cart.run()">刷新</button>
          <button aria-label="关闭购物车" class="dismiss" @click="dialog?.close()">×</button>
        </div>
        <OrderPanel v-if="mode !== 'cart'" :key="account.customer?.id" :mode="mode" @back="back" />
        <template v-else>
        <button v-if="checkout.pendingId" class="recover" @click="mode = 'recover'">核对上次下单结果</button>
        <p v-if="cart.stale" role="status">{{ cart.busy ? '正在核对购物车…' : '购物车尚未核实，请刷新后再操作。' }}</p>
        <p v-if="cart.error"  role="alert">{{ cart.error }}</p>
        <button class="ask-context" @click="ask($event, {kind:'cart',label:'我的购物车'})">✦ 问问购物助手</button>
          <div class="rows" v-if="cart.data">
          <article v-for="row in cart.data.items" :key="row.skuId">
            <img :src="row.image" alt="">
            <div>
              <strong>{{ row.name }}</strong>
              <small>{{ row.specs }}</small>
              <p class="issue" v-if="row.issue">{{ row.issue }} · 未计入合计</p>
              <div class="controls">
                <strong>{{ money(row.unitFen) }}</strong>
                <div class="stepper">
                  <button aria-label="减少一件" :disabled="cart.busy || cart.stale || row.quantity <= 1" @click="cart.run('PATCH', row.skuId)">−</button>
                  {{ row.quantity }}
                  <button aria-label="增加一件" :disabled="cart.busy || cart.stale || row.quantity >= row.available" @click="cart.run('POST', row.skuId)">+</button>
                </div>
                <button :disabled="cart.busy || cart.stale" @click="cart.run('DELETE', row.skuId)">移除</button>
              </div>
            </div>
          </article>
          <div v-if="!cart.data.count" class="empty">购物车还是空的<button @click="dialog?.close()">继续逛逛</button></div>
        </div>
        <p v-else-if="cart.busy">正在读取购物车…</p>
        <div v-if="cart.data?.count" class="summary">
          <div>可购 {{ cart.data.payableCount }} 件 · 含运费<small>加入购物车不会锁定价格和库存</small></div>
          <strong>合计 {{ money(cart.data.totalFen) }}</strong>
          <button class="checkout" :disabled="cart.busy || cart.stale || !cart.data.payableCount || !!checkout.pendingId" @click="mode = 'checkout'">去结算</button>
        </div>
        </template>
      </section>
    </dialog>
  </Teleport>
</template>

<style scoped>
.history{color:var(--blue)}
.recover{margin-bottom:12px;padding:12px;border-radius:10px;background:#edf2ff;color:var(--blue);font-weight:600}
.checkout{background:var(--blue);color:white;border-radius:10px;padding:11px 20px}
.cart-button{position:relative;white-space:nowrap}
.cart-button b{position:absolute;top:-10px;right:-11px;font-size:11px;color:white;background:var(--blue);border-radius:20px;min-width:17px;padding:0 4px}
dialog{width:min(610px,95vw)}
section{display:flex;flex-direction:column;max-height:88dvh;padding:0 24px}
.top,.controls,.summary,.stepper{display:flex;align-items:center;gap:14px}
.top,.summary{padding:18px 0;justify-content:space-between}
h2{margin:0 auto 0 0;font-size:22px}
.dismiss{font-size:24px}
.rows{overflow:auto}
article{display:grid;grid-template-columns:98px minmax(0,1fr);gap:16px;padding:20px 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
img{width:100%;height:92px;object-fit:contain}
small{display:block;color:var(--muted);margin-top:5px}
.controls{margin-top:14px;font-size:14px;flex-wrap:wrap}
.controls strong{margin-right:auto}
.stepper{border:1px solid var(--line);border-radius:9px;gap:6px}
.stepper button{width:30px;height:32px;font-size:18px}
button:disabled{opacity:.35;cursor:default}
.issue,[role=alert]{color:#ac4212;font-size:14px}
.summary{border-top:1px solid var(--line);font-size:14px;flex-wrap:wrap}
.summary strong{color:var(--blue);font-size:20px}
@media(max-width:1080px){.cart-button span{display:none}}
@media(max-width:520px){section{padding:0 15px}article{grid-template-columns:52px minmax(0,1fr);gap:10px}.controls{gap:8px}.summary strong{font-size:17px}}
</style>
