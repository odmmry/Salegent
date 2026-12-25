<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { employees, createEmployee, updateEmployee, jobs, roles, type Employee, type Role } from '../../api/employees'
import { RequestError } from '../../utils/request'

const props = defineProps<{ token: string }>()
const emit = defineEmits(['logout'])
const rows = ref<Employee[]>([])
const username = ref('')
const password = ref('')
const role = ref<Role>('OPERATOR')
const busy = ref(false)
const error = ref('')
const notice = ref('')
const editing = ref<Employee>()

async function run(action: 'list' | 'create' | 'update') {
  if (busy.value) return
  busy.value = true
  notice.value = error.value = ''
  try {
    if (action === 'create') {
      await createEmployee(props.token, username.value, password.value, role.value)
      notice.value = '已创建员工 ' + username.value
      username.value = password.value = ''
    } else if (action === 'update' && editing.value) {
      await updateEmployee(props.token, editing.value)
      notice.value = '已更新 ' + editing.value.username + '，原登录凭证已失效'
      editing.value = undefined
    }
    rows.value = await employees(props.token)
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) emit('logout')
    else error.value = e instanceof RequestError ? e.message : '操作结果未知，请刷新核对'
  } finally {
    busy.value = false
  }
}
onMounted(() => run('list'))
</script>

<template>
  <form @submit.prevent="run('create')">
    <label>员工账号<input v-model.trim="username" required pattern="[A-Za-z0-9_]{3,24}" placeholder="字母、数字或下划线" /></label>
    <label>初始密码<input v-model="password" required minlength="6" maxlength="128" type="password" autocomplete="new-password" placeholder="至少 6 位" /></label>
    <label>岗位<select v-model="role"><option v-for="(text,key) in jobs" :value="key" :key="key">{{ text }}</option></select></label>
    <button class="primary" :disabled="busy">创建员工</button>
    <button type="button" :disabled="busy" @click="run('list')">刷新</button>
  </form>
  <p role="alert" v-if="error">{{ error }}</p>
  <p role="status" v-if="notice">{{ notice }}</p>
  <article v-for="row in rows" :key="row.id">
    <strong>{{ row.username }}</strong>
    <template v-if="editing && editing.id === row.id">
      <select aria-label="调整岗位" v-model="editing.role"><option v-for="(text,key) in jobs" :value="key" :key="key">{{ text }}</option></select>
      <label><input type="checkbox" v-model="editing.enabled" /> 启用账号</label>
      <button :disabled="busy" @click="editing = undefined">取消</button>
      <button class="primary" :disabled="busy" @click="run('update')">保存并撤销旧登录</button>
    </template>
    <template v-else>
      <span>{{ roles[row.role] }}</span>
      <span :class="{disabled: !row.enabled}">{{ row.enabled ? '正常' : '已停用' }}</span>
      <button v-if="row.role !== 'ADMIN'" :disabled="busy" @click="editing = {...row}">调整权限</button>
    </template>
  </article>
</template>

<style scoped>
form,article{display:flex;align-items:center;flex-wrap:wrap;gap:14px;padding:18px;border-radius:14px;background:#fff;margin-bottom:10px;border:1px solid #e2e7f0}
form{align-items:flex-end;margin-bottom:22px}
strong{width:22%;min-width:105px;overflow-wrap:anywhere}
span{min-width:90px}
form input,form select{display:block;margin-top:5px}
button,select,form input{padding:10px 14px;font:inherit;border-radius:9px;border:1px solid #d3dcea;background:white}
button{cursor:pointer;color:#164bce}
.primary{background:#2455e5;color:white}
.disabled,[role=alert]{color:#b32f22}
[role=status]{color:#057450}
</style>
