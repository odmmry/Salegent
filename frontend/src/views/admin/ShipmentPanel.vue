<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { advanceShipment, shipmentLabels, warehouse, type Order, type Stage } from '../../api/orders'
import { RequestError } from '../../utils/request'
import ShipmentTimeline from '../../components/ShipmentTimeline.vue'

const props = defineProps<{ token: string }>()
const emit = defineEmits(['logout'])
const orders = ref<Order[]>([])
const query = ref('')
const filter = ref('')
const busy = ref(false)
const error = ref('')
const review = ref('')

// 每个按钮只提交一个明确的目标阶段，避免旧页面的重复点击连续推进物流。
const next: Partial<Record<Stage, {target: Stage; label: string}>> = {
  PAID: { target: 'SHIPPING', label: '开始打包' },
  SHIPPING: { target: 'SHIPPED', label: '核对出库' },
  SHIPPED: { target: 'IN_TRANSIT', label: '模拟运输' },
  IN_TRANSIT: { target: 'DELIVERED', label: '模拟签收' },
  DELIVERED: { target: 'COMPLETED', label: '完成订单' },
}
const rows = computed(() => orders.value.filter(o => (!filter.value || o.status === filter.value)
  && [o.orderId, o.trackingNo, ...o.items.map(i => i.name + ' ' + i.skuId)].join(' ')
    .toLowerCase().includes(query.value.trim().toLowerCase()))
  .map(order => ({order, stage: order.status as Stage, action: next[order.status as Stage]})))

async function update(id?: string, target?: Stage) {
  if (busy.value) return
  busy.value = true
  review.value = error.value = ''
  try {
    if (id && target) {
      const changed = await advanceShipment(props.token, id, target)
      orders.value = orders.value.map(o => o.orderId === id ? changed : o)
    } else orders.value = await warehouse(props.token)
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) emit('logout')
    error.value = e instanceof RequestError && e.status < 500 ? e.message : '暂时无法确认结果，请刷新订单核对。'
  } finally {
    busy.value = false
  }
}
onMounted(() => update())
</script>

<template>
  <section>
    <div class="bar">
      <input v-model="query" type="search" placeholder="搜索订单号、运单号、商品或 SKU" aria-label="搜索发货订单">
      <select v-model="filter" aria-label="按物流状态筛选">
        <option value="">全部状态</option>
        <option v-for="(label,stage) in shipmentLabels" :key="stage" :value="stage">{{ label }}</option>
      </select>
      <button :disabled="busy" @click="update()">刷新订单</button>
    </div>
    <p role="alert" v-if="error">{{ error }}</p>
    <p v-if="!busy && !rows.length && !error">没有符合条件的订单</p>
    <article v-for="{order,stage,action} in rows" :key="order.orderId!">
      <div class="bar"><b>{{ shipmentLabels[stage] }}</b><small>订单号 {{ order.orderId }}</small></div>
      <div class="item" v-for="item in order.items" :key="item.skuId">
        <img :src="item.image" alt="">
        <div><strong>{{ item.name }}</strong><small>{{ item.skuId }} · {{ item.specs }}</small></div>
        <strong>× {{ item.quantity }}</strong>
      </div>
      <ShipmentTimeline :order="order" />
      <div class="bar actions" v-if="action && order.orderId">
        <template v-if="review === order.orderId">
          <span>确认整单交给快递？出库将扣减实物库存。</span>
          <button @click="review = ''">返回</button>
          <button class="primary" :disabled="busy" @click="update(order.orderId, 'SHIPPED')">确认出库</button>
        </template>
        <button v-else class="primary" :disabled="busy"
          @click="action.target === 'SHIPPED' ? review = order.orderId : update(order.orderId, action.target)">
          {{ action.label }}
        </button>
      </div>
    </article>
  </section>
</template>

<style scoped>
.bar{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.actions{justify-content:flex-end;margin-top:12px}
article{background:white;border:1px solid #e2e8f3;border-radius:16px;margin-top:18px;padding:20px}
input,button,select{font:inherit;border:1px solid #d6dfef;border-radius:9px;background:white;color:#233253;padding:10px 14px}
input{flex:1;min-width:0;flex-basis:260px}
button,select{cursor:pointer}
.primary{background:#2457da;color:white}
button:disabled{opacity:.6}
b{color:#2254dc}
small{color:#65738b;display:block;overflow-wrap:anywhere}
.item{display:grid;grid-template-columns:64px minmax(0,1fr) auto;gap:14px;align-items:center;margin-top:14px;padding:14px 0;border-top:1px solid #edf1f7}
img{width:100%;height:54px;object-fit:contain}
[role=alert]{color:#ac351b}
</style>
