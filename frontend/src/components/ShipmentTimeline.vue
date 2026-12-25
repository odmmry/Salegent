<script setup lang="ts">
import { shipmentLabels, type Order } from '../api/orders'

defineProps<{ order: Order }>()
</script>

<template>
  <div class="timeline" v-if="order.events.length">
    <strong>模拟物流</strong>
    <div v-if="order.trackingNo" class="number">运单号 {{ order.trackingNo }}</div>
    <p v-if="order.trackingDelayed" role="status">物流同步延迟，以下为上次确认的记录。请稍后刷新。</p>
    <ol>
      <li v-for="event in [...order.events].reverse()" :key="event.status">
        <span>{{ shipmentLabels[event.status] }}</span>
        <time>{{ new Date(event.time * 1000).toLocaleString('zh-CN', { hour12: false }) }}</time>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.timeline{padding:15px;background:#f5f8fd;margin:16px 0;border-radius:12px;color:#293753;font-size:14px}
.number{color:#576883;overflow-wrap:anywhere;font-size:13px;margin-top:5px}
p{margin:10px 0;color:#8b530b;font-size:13px}
ol{margin:14px 0 0;padding:0;list-style:none}
li{display:flex;justify-content:space-between;gap:4px 12px;flex-wrap:wrap;position:relative;padding:0 0 12px 20px;color:#65738b}
li:before{content:'';position:absolute;background:#ccd6e6;left:0;top:6px;width:8px;height:8px;border-radius:50%}
li:not(:last-child):after{content:'';position:absolute;width:2px;background:#dde4ee;top:14px;bottom:-6px;left:3px}
li:last-child{padding-bottom:0}
li:first-child{color:#2156df;font-weight:600}
li:first-child:before{background:#2156df}
time{font-weight:400;font-size:13px}
</style>
