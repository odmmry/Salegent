<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { listPrices, updatePrice, type Price } from '../../api/price'
import { getAdminCatalog } from '../../api/listing'
import ListingPanel from './ListingPanel.vue'
import { money, valueOf } from '../../utils/product'
import { RequestError } from '../../utils/request'

import RefundPanel from './RefundPanel.vue'
import ShipmentPanel from './ShipmentPanel.vue'
import ProductEditor from './ProductEditor.vue'
import type { Storefront } from '../../types/product'

import KnowledgePanel from './KnowledgePanel.vue'
import EmployeePanel from './EmployeePanel.vue'
import { login, restoreStaff, changePassword, logoutStaff, roles, type Employee } from '../../api/employees'

const employee = ref<Employee>()
const username = ref('')
const password = ref('')
const remember = ref(false)
const restoring = ref(true)
const security = ref<HTMLDialogElement>()
const currentPassword = ref('')
const nextPassword = ref('')
const repeatPassword = ref('')
const passwordError = ref('')
const admin = computed(() => employee.value?.role === 'ADMIN')
const operator = computed(() => admin.value || employee.value?.role === 'OPERATOR')
const warehouse = computed(() => admin.value || employee.value?.role === 'WAREHOUSE')
const support = computed(() => admin.value || employee.value?.role === 'SUPPORT')
const tab = ref('price')
const catalog = ref<Storefront>()
const token = ref('')
const items = ref<Price[]>([])
const specs = ref<Record<string, string>>({})
const query = ref('')
const signedIn = ref(false)
const busy = ref(false)
const notice = ref('')
const error = ref('')
const dialog = ref<HTMLDialogElement>()
const selected = ref<Price>()
const price = ref('')
const conflict = ref(false)
const matching = computed(() =>
  items.value.filter(item => [item.brand, item.name, item.skuId, specs.value[item.skuId]]
    .join(' ').toLowerCase().includes(query.value.trim().toLowerCase())))
const valid = computed(() => /^[0-9]{1,8}([.][0-9]{1,2})?$/.test(price.value)
  && Number(price.value) > 0 && Number(price.value) <= 21474836.47)
const cents = computed(() => Math.round(Number(price.value) * 100))

// 浏览器持有 HttpOnly Cookie，页面只保存当前员工会话的校验值。
onMounted(() => enter(true))
async function enter(restore = false) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const session = restore ? await restoreStaff() : await login(username.value, password.value, remember.value)
    username.value = session.employee.username
    token.value = session.token
    employee.value = session.employee
    tab.value = operator.value ? 'price' : warehouse.value ? 'shipping' : 'refund'
    signedIn.value = true
    if (operator.value) await load()
  } catch (e) {
    if (!restore || !(e instanceof RequestError && e.status === 401))
      error.value = e instanceof RequestError ? e.message : '暂时无法登录，请检查服务状态'
  } finally {
    restoring.value = false
    password.value = ''
    busy.value = false
  }
}

function clearPasswords() {
  currentPassword.value = nextPassword.value = repeatPassword.value = passwordError.value = ''
}

async function savePassword() {
  if (busy.value) return
  if (nextPassword.value !== repeatPassword.value) {
    passwordError.value = '两次输入的新密码不一致'
    return
  }
  busy.value = true
  try {
    await changePassword(token.value, currentPassword.value, nextPassword.value)
    logout()
    notice.value = '密码已修改，请用新密码重新登录。'
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) {
      logout()
      error.value = e.message
    } else passwordError.value = e instanceof RequestError ? e.message : '操作结果未知，请重新登录核对'
  } finally {
    busy.value = false
  }
}

async function exit() {
  busy.value = true
  try {
    await logoutStaff(token.value)
    logout()
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) logout()
    else error.value = '退出未确认，请检查网络后重试'
  } finally {
    busy.value = false
  }
}

function logout() {
  security.value?.close()
  employee.value = selected.value = undefined
  token.value = query.value = notice.value = error.value = ''
  items.value = []
  catalog.value = undefined
  specs.value = {}
  signedIn.value = false
  dialog.value?.close()
}

async function refreshListing(message: string) {
  await load()
  if (!error.value) notice.value = message
}

async function load() {
  busy.value = true
  notice.value = error.value = ''
  try {
    const rows = await listPrices(token.value)
    const store = await getAdminCatalog(token.value)
    const labels: Record<string, string> = {}
    for (const { model, variants } of store.groups) {
      const category = store.categories.find(c => c.id === model.category)!
      const fields = store.templates[category.template].fields.filter(f =>
        f.filterable || new Set(variants.map(v => v.attributes[f.key])).size > 1)
      for (const v of variants) {
        labels[v.skuId] = fields.filter(f => v.attributes[f.key]).map(f => valueOf(v, f)).join(' · ')
      }
    }
    catalog.value = store
    specs.value = labels
    items.value = rows
    signedIn.value = true
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) logout()
    error.value = e instanceof RequestError && e.status === 401 ? e.message : '无法读取报价，请检查 MySQL 模式与服务状态。'
  } finally {
    busy.value = false
  }
}

function edit(row: Price) {
  selected.value = row
  price.value = (row.priceFen / 100).toFixed(2)
  error.value = notice.value = ''
  conflict.value = false
  dialog.value?.showModal()
}

async function save() {
  const row = selected.value
  if (!row || busy.value || !valid.value || cents.value === row.priceFen || conflict.value) return
  busy.value = true
  error.value = ''
  try {
    const updated = await updatePrice(token.value, row, price.value)
    items.value = items.value.map(item => item.skuId === row.skuId ? updated : item)
    notice.value = row.skuId + ' 已从 ' + money(row.priceFen) + ' 调整为 ' + money(updated.priceFen)
    dialog.value?.close()
  } catch (e) {
    if (e instanceof RequestError && e.status === 401) logout()
    conflict.value = !(e instanceof RequestError) || e.status !== 400
    error.value = e instanceof RequestError && e.status < 500 ? e.message : '保存结果未知，请刷新报价后核实。'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <header><nav><strong>Salegent <span> / 商家工作台</span></strong><a href="/">返回商城 ↗</a>
    <button v-if="signedIn" @click="exit" :disabled="busy">退出</button></nav></header>
  <main>
    <p v-if="restoring">正在检查登录状态…</p>
    <form class="login" v-else-if="!signedIn" @submit.prevent="enter()">
      <h1>员工登录</h1>
      <p>使用分配的员工账号登录，工作台将展示你负责的业务。</p>
      <label>员工账号<input required autocomplete="username" v-model.trim="username" /></label>
      <label>密码<input required type="password" autocomplete="current-password" v-model="password" /></label>
      <label class="remember"><input type="checkbox" v-model="remember" /> 在这台设备保持登录 8 小时</label>
      <p role="status" v-if="notice">{{ notice }}</p>
      <p role="alert" v-if="error">{{ error }}</p>
      <button class="primary" :disabled="busy">{{ busy ? '正在验证…' : '进入工作台' }}</button>
    </form>
    <template v-else>
      <p v-if="employee">{{ employee.username }} · {{ roles[employee.role] }}　<button @click="security?.showModal()" :disabled="busy">修改密码</button></p>
      <h1>{{ tab === 'knowledge' ? '知识资料' : tab === 'employees' ? '员工管理' : tab === 'shipping' ? '发货与物流' : tab === 'refund' ? '退款与退货' : '商品管理' }}</h1>
      <div class="switch">
        <button v-if="operator" :aria-pressed="tab === 'price'" @click="tab = 'price'; notice = ''">商品价格</button>
        <button v-if="operator" :aria-pressed="tab === 'listing'" @click="tab = 'listing'; notice = ''">上下架</button>
        <button v-if="operator" :aria-pressed="tab === 'edit'" @click="tab = 'edit'; notice = ''">商品资料</button>
        <button v-if="operator" :aria-pressed="tab === 'knowledge'" @click="tab = 'knowledge'; notice = ''">知识资料</button>
        <button v-if="warehouse" :aria-pressed="tab === 'shipping'" @click="tab = 'shipping'; notice = ''">发货与物流</button>
        <button v-if="warehouse || support" :aria-pressed="tab === 'refund'" @click="tab = 'refund'; notice = ''">退款与退货</button>
        <button v-if="admin" :aria-pressed="tab === 'employees'" @click="tab = 'employees'; notice = ''">员工管理</button>
      </div>
      <div v-if="operator && ['price','listing','edit'].includes(tab)" class="tools">
        <input type="search" v-model="query" placeholder="搜索商品、配置或 SKU" aria-label="搜索报价" />
        <span>匹配 {{ matching.length }} 个配置</span>
        <button @click="load" :disabled="busy">{{ tab !== 'price' ? "刷新列表" : "刷新报价" }}</button>
      </div>
      <p role="status" v-if="notice">{{ notice }}</p>
      <p role="alert" v-if="error && !selected">{{ error }}</p>
      <KnowledgePanel v-if="tab === 'knowledge' && operator" :token="token" :admin="admin" @logout="logout" />
      <EmployeePanel v-else-if="tab === 'employees' && admin" :token="token" @logout="logout" />
      <ShipmentPanel v-else-if="tab === 'shipping'" :token="token" @logout="logout" />
      <RefundPanel :can-review="support" :can-receive="warehouse" v-else-if="tab === 'refund'" :token="token" @logout="logout" />
      <ProductEditor v-else-if="tab === 'edit' && catalog" :catalog="catalog" :token="token" :busy="busy"
        :matches="matching.map(row => row.skuId)" @refresh="refreshListing" @logout="logout" />
      <ListingPanel v-else-if="tab === 'listing'" :items="items" :specs="specs" :query="query" :token="token"
        :busy="busy" @refresh="refreshListing" @logout="logout" />
      <div v-else class="table">
        <table>
          <thead><tr><th>商品与配置</th><th>售价</th><th>运费</th><th>可售</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="row in matching" :key="row.skuId">
              <td><strong>{{ row.name }}</strong><small>{{ row.skuId }} · {{ specs[row.skuId] }}</small></td>
              <td><strong>{{ money(row.priceFen) }}</strong></td><td>{{ money(row.shippingFen) }}</td>
              <td>{{ row.available || '缺货' }}</td>
              <td><button :disabled="busy" @click="edit(row)">改价</button></td>
            </tr>
          </tbody>
        </table>
        <p v-if="!matching.length">没有匹配的配置</p>
      </div>
    </template>
    <dialog ref="security" @close="clearPasswords" @cancel="busy && $event.preventDefault()">
      <form v-if="signedIn" @submit.prevent="savePassword">
        <h2>修改密码</h2>
        <p>{{ username }} · 修改后所有设备都需重新登录。</p>
        <input type="hidden" autocomplete="username" :value="username" />
        <label>当前密码<input v-model="currentPassword" type="password" required autocomplete="current-password" /></label>
        <label>新密码<input v-model="nextPassword" type="password" required minlength="6" maxlength="128" autocomplete="new-password" placeholder="6 至 128 位" /></label>
        <label>确认新密码<input v-model="repeatPassword" type="password" required autocomplete="new-password" /></label>
        <p v-if="passwordError" role="alert">{{ passwordError }}</p>
        <footer><button type="button" :disabled="busy" @click="security?.close()">取消</button>
          <button class="primary" :disabled="busy">确认修改</button></footer>
      </form>
    </dialog>
    <dialog ref="dialog" @close="selected = undefined; if (signedIn) error = ''" @cancel="busy && $event.preventDefault()">
      <form v-if="selected" @submit.prevent="save">
        <h2>调整售价</h2>
        <strong>{{ selected.name }}</strong>
        <small>{{ selected.skuId }} · {{ specs[selected.skuId] }}</small>
        <p>当前售价 {{ money(selected.priceFen) }} · 运费 {{ money(selected.shippingFen) }} 保持不变</p>
        <label>新售价（元）<input inputmode="decimal" v-model.trim="price" :disabled="busy || conflict" /></label>
        <p v-if="valid">调整后含运费 {{ money(cents + selected.shippingFen) }}</p>
        <p v-else role="alert">请输入 0.01 至 21474836.47 元，最多两位小数。</p>
        <p role="alert" v-if="error">{{ error }}</p>
        <footer><button type="button" :disabled="busy" @click="dialog?.close()">取消</button>
          <button v-if="conflict" class="primary" type="button" @click="dialog?.close(); load()">刷新报价</button>
          <button v-else class="primary" :disabled="busy || !valid || cents === selected.priceFen">{{ busy ? '保存中…' : '确认改价' }}</button>
        </footer>
      </form>
    </dialog>
  </main>
</template>

<style scoped>
.switch{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:18px}
.switch button[aria-pressed=true]{background:#142348;color:white}
:global(body){margin:0;background:#f4f6fa;color:#182039;font:15px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}
*{box-sizing:border-box}
header{background:#142348;color:white}
nav,main{width:min(1120px,92%);margin:auto}
nav,.tools,footer{display:flex;align-items:center;gap:16px}
nav{height:68px;font-size:19px}
nav span,nav a{color:#e1e8ff;font-size:14px;font-weight:400}
nav a{margin-left:auto;text-decoration:none}
nav button{background:transparent;color:white;border-color:#ffffff55}
h1{font-size:27px;margin:32px 0 20px}
h2,.login h1{margin:0 0 18px}
.tools{margin-bottom:18px;font-size:14px;color:#556480;flex-wrap:wrap}
.tools input{width:min(360px,100%);margin-right:auto}
.table,form{background:white;border:1px solid #e2e7f0;border-radius:16px}
.table{overflow:auto;margin-bottom:40px}
.table p{text-align:center}
table{width:100%;border-collapse:collapse;min-width:650px;text-align:left}
td,th{padding:15px 20px;border-bottom:1px solid #edf0f6;white-space:nowrap}
td:first-child{width:54%;white-space:normal}
th{background:#f9faff;font-size:13px;color:#526181}
small{display:block;margin-top:4px;color:#68748b}
button,input{font:inherit;padding:9px 14px;border:1px solid #d3dcea;border-radius:9px;background:white}
button{cursor:pointer;color:#164bce;font-weight:550;font-size:14px}
button:hover{border-color:currentColor}
button:disabled{opacity:.5;cursor:default}
.primary{color:white;background:#2455e5;border-color:transparent}
form{padding:clamp(18px,4vw,34px)}
.login{max-width:430px;margin:12vh auto;box-shadow:0 10px 36px #2035680a}
.remember{display:flex;align-items:center;gap:8px;font-size:14px;font-weight:400}
.remember input{width:16px;height:16px;margin:0;accent-color:#2455e5}
.login button,label input{width:100%}
label input{display:block;margin-top:7px}
label{display:block;font-weight:550;margin:20px 0}
p{color:#566480;font-size:14px}
[role=alert]{color:#b32f22}
[role=status]{color:#057450}
dialog{width:min(440px,94%);padding:0;border:none;border-radius:16px;color:inherit}
dialog::backdrop{background:#10183369}
footer{justify-content:flex-end;margin-top:24px}
@media(max-width:520px){nav{gap:8px;font-size:16px}nav span{font-size:12px}.tools{gap:10px}.tools button{margin-left:auto}}
</style>
