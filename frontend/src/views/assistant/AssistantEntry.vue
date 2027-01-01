<script setup lang="ts">
import { nextTick, ref, shallowRef, watch } from 'vue'
import { useAccount } from '../../stores/account'
import Icon from '../../components/Icon.vue'
import type ShoppingAssistant from './ShoppingAssistant.vue'
import type { Reference } from './assistant'

defineOptions({ inheritAttrs: false })
const account = useAccount()
const panel = shallowRef<typeof ShoppingAssistant>()
const assistant = ref<InstanceType<typeof ShoppingAssistant>>()
const loading = ref(false)
const failed = ref(false)
let generation = 0

// 首次打开前助手尚未挂载，退出时也必须丢弃待恢复的会话。
watch(() => account.customer?.id, (_, old) => {
  if (!old) return
  generation++
  if (!assistant.value) {
    try {
      sessionStorage.removeItem('salegent.currentChat')
      sessionStorage.removeItem('salegent.pendingRun')
    } catch { /* 当前浏览器禁用了存储 */ }
  }
}, { flush: 'sync' })

async function open(page?: Reference) {
  if (assistant.value) return assistant.value.open(page)
  if (loading.value || failed.value) return
  const current = generation
  loading.value = true
  try {
    panel.value = (await import('./ShoppingAssistant.vue')).default
    await nextTick()
    if (current === generation) show(page)
  } catch {
    failed.value = true
  } finally {
    loading.value = false
  }
}

function show(page?: Reference) { assistant.value?.open(page) }
function reload() { location.reload() }
defineExpose({ open })
</script>

<template>
  <button v-show="!assistant?.visible && !failed" class="launcher" aria-label="打开 AI 购物助手"
    :disabled="loading" @click="open()"><Icon name="spark"/>{{ loading ? '正在加载助手…' : 'AI 购物助手' }}</button>
  <div v-if="failed" class="failure" role="alert">
    助手加载失败，仍可使用商城。<button @click="reload">刷新页面</button>
    <button aria-label="关闭加载提示" @click="failed=false">×</button>
  </div>
  <component v-if="panel" :is="panel" ref="assistant" v-bind="$attrs" />
</template>

<style scoped>
.launcher,.failure{position:fixed;z-index:40;right:24px;bottom:24px;padding:14px 21px;box-shadow:0 6px 24px #1948d345}
.launcher{background:var(--blue);color:white;font-weight:650;border-radius:30px}
.launcher:hover{background:#143dc1}
.failure{background:white;border-radius:12px;max-width:calc(100vw - 32px)}
.failure button{color:var(--blue);padding:4px}
@media(max-width:760px){.launcher,.failure{right:14px;bottom:16px;padding:11px 15px;font-size:14px}}
</style>
