<script setup lang="ts">
import { ref, nextTick, onMounted, onUnmounted } from 'vue'
import { useAccount } from '../../stores/account'
import { RequestError } from '../../utils/request'

const account = useAccount()
const visible = ref(false)
const dialog = ref<HTMLDialogElement>()
const register = ref(false)
const username = ref('')
const password = ref('')
const error = ref('')

onMounted(() => {
  account.restore()
  window.addEventListener('focus', account.restore)
})
onUnmounted(() => window.removeEventListener('focus', account.restore))

async function open() {
  visible.value = true
  register.value = false
  error.value = username.value = password.value = ''
  await nextTick()
  dialog.value?.showModal()
}

defineExpose({ open })

async function submit() {
  if (account.pending) return
  error.value = ''
  try {
    await account.submit(account.customer ? 'logout' : register.value ? 'register' : 'login', username.value, password.value)
    dialog.value?.close()
  } catch (e) {
    error.value = e instanceof RequestError && e.status < 500 ? e.message : '暂时无法连接账号服务，请刷新后重试。'
  }
}
</script>

<template>
  <button v-if="account.enabled" class="account" @click="open">
    <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
      <circle cx="12" cy="8" r="4"/><path d="M4 21c0-9 16-9 16 0" stroke-linecap="round"/>
    </svg>
    <span>{{ account.customer?.username ?? '登录' }}</span>
  </button>
  <dialog v-if="visible" ref="dialog" aria-labelledby="account-title"
    @cancel="account.pending && $event.preventDefault()" @close="visible = false; password = ''">
    <form @submit.prevent="submit">
      <button type="button" class="dismiss" aria-label="关闭账号窗口" :disabled="account.pending" @click="dialog?.close()">×</button>
      <h2 id="account-title">{{ account.customer ? '我的账号' : register ? '创建账号' : '登录 Salegent' }}</h2>
      <template v-if="account.customer">
        <strong>{{ account.customer.username }}</strong>
        <p>收藏保存在当前浏览器，按账号分别显示。</p>
      </template>
      <template v-else>
        <label>用户名<input v-model.trim="username" autocomplete="username" required maxlength="24" placeholder="3–24 位字母、数字或下划线"></label>
        <label>密码<input v-model="password" type="password" :autocomplete="register ? 'new-password' : 'current-password'"
          required minlength="8" maxlength="128" placeholder="至少 8 位"></label>
      </template>
      <p v-if="error" role="alert">{{ error }}</p>
      <button class="primary" :disabled="account.pending">
        {{ account.pending ? '处理中…' : account.customer ? '退出登录' : register ? '注册并登录' : '登录' }}
      </button>
      <button type="button" v-if="!account.customer" class="toggle" :disabled="account.pending"
        @click="register = !register; password = error = ''">{{ register ? '已有账号，去登录' : '没有账号？立即注册' }}</button>
    </form>
  </dialog>
</template>

<style scoped>
.account{white-space:nowrap;gap:5px}
.account span{overflow:hidden;text-overflow:ellipsis;max-width:96px}
dialog{width:min(400px,92%);font-weight:400}
form{padding:32px;display:grid;gap:18px}
.dismiss{position:absolute;right:15px;top:12px;width:32px;font-size:24px;color:var(--muted)}
h2,p{margin:0}
strong{overflow-wrap:anywhere}
p,.toggle{font-size:14px;color:var(--muted)}
label{display:grid;gap:6px}
input{width:100%;border:1px solid var(--line);border-radius:10px;padding:11px 12px}
.primary{background:var(--blue);color:white;padding:12px;border-radius:10px;font-weight:600}
.toggle{color:var(--blue)}
[role=alert]{color:#bb2534}
@media(max-width:900px){.account span{max-width:63px}}
@media(max-width:760px){.account span{max-width:43px}}
@media(max-width:510px){:global(nav .shop){display:none}}
@media(max-width:390px){:global(nav){gap:7px}:global(nav .logo){font-size:17px}:global(nav .saved){font-size:12px}.account{font-size:12px}.account svg{display:none}}
</style>
