<script setup lang="ts">
import { computed, ref } from 'vue'
import { submitRefund, type RefundOptions, type Refund } from '../../api/refunds'
import { RequestError } from '../../utils/request'
import { money } from '../../utils/product'

/** 订单页和助手共用。只提交顾客确认的商品、数量和原因，金额始终由商城重算。 */
const props = defineProps<{ options: RefundOptions; disabled?: boolean }>()
const emit = defineEmits<{ submitted:[row:Refund]; cancel:[]; uncertain:[] }>()
const whole = computed(() => props.options.mode === 'WHOLE')
const choices = computed(() => props.options.items.filter(i => i.returnable > 0))
const sku = ref(choices.value.length === 1 ? choices.value[0].skuId : '')
const selected = computed(() => choices.value.find(i => i.skuId === sku.value))
const kind = ref<'return'|'exchange'|''>('')
const exchange = computed(() => !whole.value && kind.value === 'exchange')
const limit = computed(() => (exchange.value ? selected.value?.exchangeable : selected.value?.returnable) ?? 0)
const quantity = ref(1)
const reason = ref('')
const busy = ref(false)
const error = ref('')
const requestId = crypto.randomUUID()
const valid = computed(() => whole.value || (props.options.mode === 'RETURN' && selected.value &&
  Number.isInteger(quantity.value) && quantity.value >= 1 && kind.value && quantity.value <= limit.value))
const estimate = computed(() => whole.value ? props.options.wholeFen : (selected.value?.unitFen ?? 0) * quantity.value)

async function submit() {
  if (props.disabled || busy.value || !valid.value || !reason.value.trim()) return
  busy.value = true
  error.value = ''
  try {
    const row = await submitRefund(props.options.orderId, {
      requestId, reason: reason.value.trim(), skuId: whole.value ? null : sku.value,
      exchange: exchange.value, quantity: whole.value ? 0 : quantity.value,
    })
    emit('submitted', row)
  } catch (e) {
    if (e instanceof RequestError && e.status === 400) {
      error.value = e.message
      busy.value = false
      return
    }
    // 网络断开时请求可能已落库，先核对记录，不能生成另一份申请。
    emit('uncertain')
  }
}
</script>

<template>
  <form class="after-sale" @submit.prevent="submit">
    <b>{{ whole ? '整单退款' : '申请售后' }} · 尾号 {{ options.orderId.slice(-8) }}</b>
    <template v-if="whole">
      <p v-for="item in options.items" :key="item.skuId">{{ item.name }} · {{ item.specs }} × {{ item.quantity }}</p>
      <p>提交后暂停发货，审核通过后原路模拟退款。</p>
    </template>
    <template v-else>
      <label>售后商品
        <select v-model="sku" @change="quantity = 1; kind = ''"  :disabled="busy || disabled" required>
          <option disabled value="">请选择商品</option>
          <option v-for="item in choices" :key="item.skuId" :value="item.skuId">{{ item.name }} · {{ item.specs }}</option>
        </select>
      </label>
      <p v-for="item in options.items.filter(i => !i.returnable)" :key="item.skuId">
        {{ item.name }} · {{ item.specs }} · {{ item.processing ? '售后处理中' : '暂无可退数量' }}
      </p>
      <label v-if="selected">售后方式
        <select v-model="kind" :disabled="busy || disabled" @change="quantity = 1" required>
          <option disabled value="">请选择售后方式</option>
          <option value="return">退货退款</option>
          <option value="exchange" :disabled="!selected.exchangeable">同款换货 · 可换 {{ selected.exchangeable || 0 }} 件</option>
        </select>
      </label>
      <label v-if="selected && kind">申请数量 · 最多 {{ limit }} 件
        <input v-model.number="quantity" type="number" min="1" :max="limit" :disabled="busy || disabled" required />
      </label>
      <p v-if="exchange">审核时预留同款新品。寄回并验收后补发，寄回前可撤销，本次不退款。</p>
      <p v-else-if="kind">审核通过后请寄回，商家验收后发起模拟退款。</p>
    </template>
    <label>申请原因<input v-model="reason" placeholder="请简述原因" maxlength="200" :disabled="busy || disabled" required /></label>
    <strong v-if="exchange && valid">同款换货 × {{ quantity }} 件</strong>
    <strong v-else-if="valid">预计退款 {{ money(estimate) }}</strong>
    <p v-if="error" role="alert">{{ error }}</p>
    <div class="buttons">
      <button type="button" :disabled="busy || disabled" @click="emit('cancel')">取消</button>
      <button class="submit" type="submit" :disabled="busy || disabled || !valid || !reason.trim()">
        {{ busy ? '正在提交…' : exchange ? '确认申请换货' : '确认提交申请' }}
      </button>
    </div>
  </form>
</template>

<style scoped>
.after-sale{white-space:normal;background:#f5f8fd;padding:14px;border-radius:14px;margin-top:12px;font-size:14px;line-height:1.55;min-width:0}
b,strong{display:block;color:#151d32;font-size:15px}
p,label{display:block;margin:10px 0;color:#455477}
input,select{box-sizing:border-box;display:block;width:100%;min-width:0;margin-top:5px;padding:9px;border:1px solid var(--line);border-radius:9px;background:white;color:#151d32;font:inherit}
.buttons{display:flex;gap:8px;margin-top:12px}
button{border-radius:10px;padding:10px 14px;background:white;color:#455477;font-weight:600}
.submit{flex:1;background:var(--blue);color:white}
button:disabled{opacity:.5}
[role=alert]{color:#b42727}
</style>
