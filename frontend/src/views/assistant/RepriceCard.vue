<script setup lang="ts">
import { computed, ref } from 'vue'
import { money } from '../../utils/product'

const props = defineProps<{offer:{baseFen:number; nonce:string; extra:number|null}; disabled:boolean}>()
const emit = defineEmits<{choose:[extra:number]}>()
const extra = ref<number|''>(props.offer.extra ?? '')
const valid = computed(() => typeof extra.value === 'number' && Number.isInteger(extra.value) && extra.value>=0 && extra.value<=1000000)
const total = computed(() => Math.floor(props.offer.baseFen/100)+Number(extra.value))
</script>

<template>
  <section class="replace">
    <strong>退货后重新选购</strong>
    <label>试算 {{ money(offer.baseFen) }} + <input aria-label="追加预算" type="number" v-model.number="extra" min="0" max="1000000" step="1" placeholder="追加" :disabled="disabled"> 元</label>
    <p>以试算额为基准，预算取整到元。只看新商品，不提交退货申请。</p>
    <button :disabled="disabled || !valid" @click="emit('choose', Number(extra))">{{valid ? '按 '+money(total*100)+' 重新选购' : '填写追加预算（整数元）'}}</button>
  </section>
</template>
<style scoped>
.replace{border:1px solid #cedeef;padding:14px;margin:14px 0;border-radius:15px;white-space:normal;background:#f5f8ff;font-size:14px}
label{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:10px}
input{width:96px;border-radius:8px;padding:7px;border:1px solid #b4c6e8;color:inherit;background:white}
p{margin:8px 0;color:#52637a;font-size:13px}
button{width:100%;padding:9px;border-radius:10px;background:var(--blue);color:white;font-weight:600}
button:disabled{opacity:.52}
</style>
