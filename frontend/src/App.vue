<script setup lang="ts">
import { defineAsyncComponent } from 'vue'

// 管理端独立入口，不在消费者页面加载管理组件和样式。
const page = location.pathname === '/admin/prices'
  ? defineAsyncComponent(() => import('./views/admin/index.vue'))
  : defineAsyncComponent(() => import('./views/product/index.vue'))
</script>

<template>
  <component :is="page" />
</template>
