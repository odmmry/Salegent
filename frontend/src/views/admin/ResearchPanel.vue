<script setup lang="ts">
import { ref } from 'vue'
import { guides } from '../../api/knowledge'

type Source = {
  topic: string; title: string; url: string; checked: string; fetched: number
  text: string; proposal?: string; active: number; expired: boolean; revision: number; state: string
}
const props = defineProps<{token: string; admin: boolean}>()
const rows = ref<Source[]>([])
const loading = ref(false)
const message = ref('')
const states: Record<string,string> = {
  seed: '内置资料', same: '与原文一致', unmatched: '页面结构或内容变动', pending: '待核对',
  offline: '来源暂不可达', publish: '已复核', reject: '已驳回', withdraw: '已撤下',
}
async function update(row?: Source, action?: string) {
  if (loading.value) return
  if (action === 'publish' && !window.confirm('已对照原文确认机型、版本、测试条件及数据一致，发布该条资料？')) return
  if (action === 'withdraw' && !window.confirm('撤下后新回答将停止引用，确认撤下？')) return
  loading.value = true
  message.value = ''
  try {
    if (row) await guides(props.token, '/research/'+row.topic, {action, revision: row.revision})
    rows.value = await guides<Source[]>(props.token, '/research')
    if (action === 'refresh') message.value = '已读取最新核对结果。两分钟内重复检查会复用上一次结果。'
  } catch (err) {
    message.value = err instanceof Error ? err.message : '暂时无法读取资料'
  } finally {
    loading.value = false
  }
}
</script>
<template>
  <details class="sources" @toggle="($event.target as HTMLDetailsElement).open && update()">
    <summary>公开资料核验 · 续航、游戏与专业课程</summary>
    <p role="status">{{ message }}</p>
    <button :disabled="loading" @click="update()">刷新列表</button>
    <article v-for="row in rows" :key="row.topic">
      <header><a :href="row.url" target="_blank" rel="noopener noreferrer">{{ row.title }} ↗</a>
        <strong>{{ row.active && !row.expired ? '可引用' : '已停用' }}</strong>
      </header>
      <small>核对日期 {{ row.checked }} · {{ states[row.state] }} <span v-if="row.fetched"> · 上次尝试 {{ new Date(row.fetched*1000).toLocaleString() }}</span></small>
      <p>{{ row.text }}</p>
      <p v-if="row.proposal" class="proposal">待审内容　{{ row.proposal }}</p>
      <button :disabled="loading" @click="update(row,'refresh')">联网核对</button>
      <template v-if="admin">
        <button v-if="row.active" :disabled="loading" @click="update(row,'withdraw')">撤下</button>
        <template v-if="row.proposal">
          <button :disabled="loading" @click="update(row,'publish')">审核发布</button>
          <button :disabled="loading" @click="update(row,'reject')">驳回</button>
        </template>
      </template>
    </article>
  </details>
</template>
<style scoped>
.sources { padding:16px 20px; background:white; border:1px solid #dfe4ed; border-radius:12px; margin-bottom:16px }
summary { cursor:pointer; font-weight:600 }
article { padding:16px 0; border-top:1px solid #e6eaf2; margin-top:14px }
header { display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px; margin-bottom:8px }
a { color:#2051c6 }
p { line-height:1.6; font-size:14px }
small { color:#63718a }
.proposal { background:#fff5dc; padding:10px }
button { background:white; border:1px solid #bac6db; border-radius:8px; padding:7px 12px; margin-right:8px; cursor:pointer }
</style>
