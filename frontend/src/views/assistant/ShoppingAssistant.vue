<script setup lang="ts">
import { defineAsyncComponent, computed, ref, nextTick, watch, onUnmounted } from 'vue'
import { useAccount } from '../../stores/account'
import { useCart } from '../../stores/cart'
import { useCatalog } from '../../stores/product'
import RankingEvidence, { type Ranking } from './RankingEvidence.vue'
import SelectionOptions, { type SelectionOption } from './SelectionOptions.vue'
import Icon from '../../components/Icon.vue'
import CancelOrderCard from './CancelOrderCard.vue'
import ChatHistory from './ChatHistory.vue'
import ChatCheckout from './ChatCheckout.vue'
import ShoppingPlan from './ShoppingPlan.vue'
import PlanMemoryCard from './PlanMemoryCard.vue'
import type { MemoryCard } from './planSummary'
import RepriceCard from './RepriceCard.vue'
import PaymentReviewCard from './PaymentReviewCard.vue'
import type { PaymentReview } from '../../api/paymentInquiry'
import RefundApplication from '../customer/RefundApplication.vue'
import type { RefundOptions, Refund } from '../../api/refunds'
import { labels as refundLabels } from '../../api/refunds'
import { money, formatSpec } from '../../utils/product'
import { streamChat, runUrl } from './chatStream'
import type { Reference } from './assistant'

const ReplyTrace = import.meta.env.DEV && ['127.0.0.1', 'localhost'].includes(location.hostname)
  ? defineAsyncComponent(() => import('./ReplyTrace.vue')) : null

type Card = { name: string; brand?:string; sku: string; content_version?: number; stock: number; yuan: number; specs: Record<string,string> }
type Message = { text: string; mine?: boolean; products?: Card[]; ranking?: Ranking; action?: string
  previewFields?: string[]
  recheck?: boolean
  status?: 'sending' | 'added' | 'cancelled' | 'check'
  evidence?: {url?:string; text:string; reviewed?:string; title?:string; page?:number}[]
  traceId?: string
  paused?: boolean
  memory?: MemoryCard
  paymentReview?: PaymentReview
  refund?: RefundOptions
  cancelTarget?: string
  offer?: {nonce:string; extra:number|null; baseFen:number}
  adjustments?: SelectionOption[]
  selectionDeadline?: number
  choices?: {order_id:string; day:string; name:string}[]
  constraints?: {requirement:string; candidates:number; verified_filter:boolean}[]
  warning?: string
  note?: string
  expired?: boolean
}
const emit = defineEmits(['login','cart','orders','recover','product'])
const account = useAccount()
const shop = useCatalog()
const cart = useCart()
let loginPreview: Message | undefined
const visible = ref(false)
const question = ref('')
const messages = ref<Message[]>([])
const pending = ref(false)
const history = ref<HTMLElement>()
const input = ref<HTMLInputElement>()
const reference = ref<Reference>()
const suggestions = computed(() => {
  switch(reference.value?.kind) {
    case 'product': return ['这款商品的配置和价格怎么样？','有更便宜的同类商品吗？']
    case 'cart': return ['购物车里的商品合计多少钱？']
    case 'order': return ['这笔订单怎么扣了两次款？','这笔订单能退吗？能退多少钱？','这笔订单发货了吗？','查一下这笔订单的退款进度']
    case 'refund': return ['这笔订单的退款进度怎么样？']
    default: return ['预算 8000 元，推荐两款笔记本电脑','帮我核对购物车里的商品','昨天买的商品发货了吗？','查看我的退款进度']
  }
})
let cartEvent: {sku:string; status:'added'|'cancelled'|'check'} | undefined
const sessionKey = 'salegent.currentChat'
const runKey = 'salegent.pendingRun'
const activeRun = ref('')
const progress = ref('')
const preview = ref('')
const stopping = ref(false)
function clearRun() {
  sessionStorage.removeItem(runKey)
  activeRun.value = preview.value = progress.value = ''
  stopping.value = false
}
async function stop() {
  const id = activeRun.value
  if (!id || stopping.value) return
  stopping.value = true
  try {
    const res = await fetch(runUrl(id)+'/cancel', {method:'POST', signal:AbortSignal.timeout(5000)})
    if (!res.ok) throw new Error()
    // 取消与最终提交可能同时到达，由流中的终态决定 UI。
  } catch {
    if (activeRun.value === id) {
      stopping.value = false
      progress.value = '暂未确认停止，请重试'
    }
  }
}
let continuation = sessionStorage.getItem(sessionKey) || undefined
let revision: number | undefined
const historyOpen = ref(false)
const historyFailed = ref(false)
const earlier = ref<number>()
let resumed = false
const recording = ref(false)
const checkingOut = ref(false)
const planRevision = ref(0)
function onPlanChange(deleted:boolean) {
  planRevision.value++
  if (deleted) {
    reset()
    append({text:'已删除保存的方案，已开启新对话。'})
  }
}
const savable = ref<{conditions:Record<string,unknown>; snapshot:string}>()
type Transition = {refresh_preview?:string; adjustment_id?:string; reprice?:{nonce:string;extra:number}; plan_version?:string}
function restorePlan(version:string) {
  reset()
  void send('沿用我保存的筛选条件，重新推荐合适的商品。',{plan_version:version})
}
function selectOrder(i:number, row:NonNullable<Message['choices']>[number]) {
  const original = messages.value[i-1]?.text
  reference.value={kind:'order',order_id:row.order_id,label:row.name+' · '+row.order_id.slice(-8)}
  void send('针对刚选中的这笔订单，'+(original || '帮我查一下'))
}
let request: AbortController | undefined
let retry = ''
let attempt: { payload:string; id:string } | undefined
let opener: HTMLElement | null
const retrySeconds = ref(0)
let retryTimer: ReturnType<typeof setInterval> | undefined
let pausedDraft: {text:string; transition?:Transition} | undefined

function clearPause() {
  clearInterval(retryTimer)
  retrySeconds.value=0
  pausedDraft=undefined
}

// 仅更新本地倒计时。到期后等顾客手动重试，不自动发送对话或重放确认。
function pauseAssistant(res:Response, text:string, transition?:Transition, traceId?:string) {
  clearPause()
  pausedDraft={text,transition}
  question.value=text
  const wait=Math.min(300,Math.max(1,Number(res.headers.get('Retry-After')) || 60))
  const until=Date.now()+wait*1000
  retrySeconds.value=Math.ceil(wait)
  retryTimer=setInterval(()=>{
    retrySeconds.value=Math.max(0,Math.ceil((until-Date.now())/1000))
    if (!retrySeconds.value) clearInterval(retryTimer)
  },1000)
  append({text:'购物助手暂时不可用。这条消息已留在输入框，你可以稍后重试，或直接在商城操作。',paused:true,traceId})
}
onUnmounted(() => { request?.abort(); clearPause() })

function open(page?: Reference) {
  opener = document.activeElement as HTMLElement
  if (page && !pending.value) {
    clearPause()
    reference.value = page
    question.value = ''
    retry = ''
    request?.abort()
    pending.value = false
  }
  visible.value = true
  const saved = sessionStorage.getItem(runKey)
  if (!pending.value && saved && !resumed) void send('', undefined, saved)
  else if (!resumed && continuation && !pending.value) void restoreHistory()
  nextTick(() => { input.value?.focus(); if (history.value) history.value.scrollTop = history.value.scrollHeight })
}
defineExpose({open})
function backToChat() {
  historyOpen.value = false
  nextTick(()=>input.value?.focus())
}
function close() {
  historyOpen.value = false
  visible.value = false
  opener?.focus()
}
async function selectChat(key:string, version:number) {
  if (pending.value || recording.value || checkingOut.value || cart.busy) return
  if (key===continuation && version===revision && !historyFailed.value) return backToChat()
  await loadChat(key)
}
async function loadChat(key:string) {
  reset()
  continuation = key
  sessionStorage.setItem(sessionKey, key)
  await restoreHistory()
  input.value?.focus()
}
function reset() {
  clearRun()
  historyOpen.value = false
  historyFailed.value = false
  revision = undefined
  clearPause()
  savable.value=undefined
  checkingOut.value=false
  loginPreview = undefined
  attempt = undefined
  request?.abort()
  pending.value = false
  reference.value = continuation = undefined
  sessionStorage.removeItem(sessionKey)
  earlier.value = undefined
  resumed = false
  recording.value = false
  cartEvent = undefined
  messages.value = []
  question.value = retry = ''
}
watch(() => account.customer?.id, (id, old) => {
  historyOpen.value = false
  if (!old && id && !messages.value.length && (continuation || sessionStorage.getItem(runKey))) return
  // 游客在对话中登录后可继续确认原卡片，退出或更换账户则清空。
  if (id && !old && (loginPreview || retry)) {
    loginPreview = undefined
    question.value = retry
    retry = ''
    return
  }
  reset()
})

// 用服务端给出的剩余时间计时，避免客户端和服务端的系统时钟不同。
function selectionDeadline(res: Response) {
  const ms = Number(res.headers.get('X-Salegent-Selection-TTL-Ms'))
  return performance.now() + (Number.isFinite(ms) && ms > 0 ? Math.min(ms, 600000) : 0)
}

// 只允许恢复服务端仍认可的筛选条件，历史交易预览始终只显示文字。
async function restoreHistory(before?: number) {
  if (!continuation || pending.value) return
  const controller = new AbortController()
  request = controller
  pending.value = true
  try {
    const res = await fetch('/api/user/agent/history', {
      method:'POST', headers:{'Content-Type':'application/json'}, signal:controller.signal,
      body:JSON.stringify({continuation, before}),
    })
    if (controller.signal.aborted) return
    if (res.status === 409 || res.status === 401) {
      reset()
      append({text:'上次对话已过期或登录身份已变化，请重新描述需求。'})
      return
    }
    if (!res.ok) throw new Error()
    const data = await res.json()
    if (controller.signal.aborted) return
    // 翻阅旧页不能把当前页面的版本号推进到另一标签页刚写入的版本。
    if (!before) {
      revision = data.revision
      historyFailed.value = false
    }
    const deadline = selectionDeadline(res)
    const height = history.value?.scrollHeight || 0
    const rows: Message[] = []
    for (const turn of data.turns) {
      if (turn.event) rows.push({text:turn.event})
      if (!turn.question) continue
      rows.push({mine:true, text:turn.question})
      const names = turn.cards?.map((c:Card) => c.name).filter(Boolean).join('、')
      const products = names ? '（当时展示：' + names + '）' : ''
      const notice = turn.action === 'purchase' ? '（历史预览，如需购买请重新核价）' : turn.action === 'refund' ? '（历史试算，请重新查询资格）' : ''
      const adjustments = !before && turn === data.turns.at(-1) ? turn.adjustments : undefined
      rows.push({text:turn.answer + products + notice, evidence:turn.evidence, adjustments, selectionDeadline:deadline})
    }
    messages.value.unshift(...rows)
    earlier.value = data.before
    resumed = true
    await nextTick()
    if (history.value) history.value.scrollTop = history.value.scrollHeight - (before ? height : 0)
  } catch {
    if (!controller.signal.aborted) {
      if (before) append({text:'暂时无法加载更早的消息，请重试。'})
      else historyFailed.value = true
    }
  } finally {
    if (!controller.signal.aborted) pending.value = false
  }
}

function append(message: Message) {
  messages.value.push(message)
  nextTick(() => { if (history.value) history.value.scrollTop = history.value.scrollHeight })
}
function specs(card: Card, ranking?: Ranking, priority?: string[]) {
  const group = shop.data.groups.find(g => g.variants.some(v=>v.skuId===card.sku))
  if (!group) return ''
  const fields = shop.template(group.model.category).fields.filter(f=>card.specs[f.key])
  if (priority?.length) {
    const relevant = fields.filter(f => priority.includes(f.key))
    if (relevant.length) {
      const extra = fields.filter(f => !priority.includes(f.key)).slice(0, Math.max(0, 3-relevant.length))
      return [...relevant, ...extra].map(f => f.label + ' ' + formatSpec(card.specs[f.key], f)).join(' · ')
    }
  }
  if (ranking) {
    const ranked = ranking.by.map(key => fields.find(f => f.key === key.field))
      .filter(f => f !== undefined)
    if (ranked.length) return ranked.map(f => f.label + ' ' + formatSpec(card.specs[f.key], f)).join(' · ')
  }
  return fields.slice(0,3).map(f=>
    (f.dataType==='BOOLEAN'?f.label+' ':'')+formatSpec(card.specs[f.key],f)).join(' · ')
}
function image(sku: string) {
  return shop.data.groups.find(g => g.variants.some(v => v.skuId === sku))?.model.images[0]
}
// 回写卡片结果与商城写操作分离，失败时仅在下一轮附带事件。
async function recordEvent(event: NonNullable<typeof cartEvent>) {
  cartEvent = event
  if (!continuation) return
  recording.value = true
  try {
    const res = await fetch('/api/user/agent/events', {
      method:'POST', headers:{'Content-Type':'application/json'}, keepalive:true,
      body:JSON.stringify({continuation, event, expected_revision:revision}),
    })
    if (res.ok) {
      const data = await res.json()
      if (cartEvent === event) {
        revision = data.revision
        cartEvent = undefined
      }
    }
  } catch {
    // 保留待同步的事件，不能重试购物车 POST。
  } finally {
    if (cartEvent === event || !cartEvent) recording.value = false
  }
}

// 用户点击才发送一次加购。请求结果不明确时先核对购物车，避免重试增加数量。
async function confirmAdd(message: Message) {
  const product = message.products?.[0]
  if (!product || message.status || message.expired || pending.value || cart.busy) return
  if (!account.customer) {
    loginPreview = message
    emit('login')
    return
  }
  message.status = 'sending'
  const ok = await cart.run('POST', product.sku, Math.round(product.yuan * 100), product.content_version)
  message.status = ok ? 'added' : 'check'
  // 409 表示商城已明确拒绝旧报价。保留预览用于只读复核，网络结果不明时仅查看购物车。
  message.recheck = !ok && cart.quoteConflict && !!continuation && !!revision
  if (!message.recheck && messages.value.includes(message)) void recordEvent({sku:product.sku, status:message.status})
  message.note = ok ? '已加入购物车 · 1 件' : cart.error || '请打开购物车核对数量。'
  await nextTick()
  if (history.value) history.value.scrollTop = history.value.scrollHeight
}

function cancelAdd(message: Message) {
  const product = message.products?.[0]
  if (!product || message.status) return
  message.status = 'cancelled'
  void recordEvent({sku:product.sku, status:'cancelled'})
}

function refundSubmitted(message: Message, row: Refund) {
  message.note = '已提交售后申请 · ' + refundLabels[row.status] + ' · ' + (row.exchange ? '同款换货' : money(row.amountFen))
}

function navigate(action: string) {
  if (action === 'login') emit('login')
  else {
    close()
    emit(action === 'cart' ? 'cart' : action === 'recover' ? 'recover' : 'orders')
  }
}

async function selectChatAfterConflict(key:string, text:string, wasAction:boolean) {
  await loadChat(key)
  if (continuation !== key || !resumed) return
  if (!wasAction) question.value = text
  append({text:'这段对话已在其他页面更新，请核对最新内容后再操作。'})
}

async function send(value = question.value, transition?:Transition, resumeId?:string) {
  const text = value.trim()
  if (pending.value || (!resumeId && (historyOpen.value || historyFailed.value || retrySeconds.value || !text || recording.value || cart.busy || checkingOut.value))) return
  // 原样重试保留服务端选项编号。顾客编辑了草稿时只按新问题发送。
  if (pausedDraft && !transition && text===pausedDraft.text) transition=pausedDraft.transition
  clearPause()
  loginPreview = undefined
  const controller = new AbortController()
  request = controller
  pending.value = true
  question.value = ''
  const isolated = transition?.adjustment_id || transition?.refresh_preview
  const page = isolated ? undefined : reference.value
  const event = isolated ? undefined : cartEvent
  const body = {question:text, continuation, expected_revision:revision, event, ...transition,
    page:page && {kind:page.kind, sku:page.sku, order_id:page.order_id}}
  const payload = JSON.stringify(body)
  if (!resumeId && attempt?.payload !== payload) {
    attempt = {payload, id:crypto.randomUUID()}
    append({mine:true, text:page ? page.label + '\n' + text : text})
  }
  else if (messages.value.at(-1)?.paused) messages.value.pop()
  const client_request_id = resumeId || attempt!.id
  // 浏览器测的是界面更新，排除连接占位和重连提示，不上传问题和请求号。
  const started = performance.now()
  const measured = new Set<string>()
  const measure = (stage:'feedback'|'text'|'complete') => {
    if (resumeId || measured.has(stage)) return
    measured.add(stage)
    nextTick(()=>{
      if (controller.signal.aborted) return
      const name = 'salegent.chat.' + stage
      performance.clearMeasures(name)
      performance.measure(name,{start:started})
    })
  }
  progress.value = resumeId ? '正在恢复上次回复…' : '正在连接购物助手…'
  let traceId: string | undefined
  try {
    if (!resumeId && !continuation && !account.customer) {
      const identity = await fetch('/api/user/agent/identity', {method:'POST', signal:controller.signal})
      if (!identity.ok) throw new Error()
    }
    const res = await streamChat(client_request_id, resumeId ? undefined : JSON.stringify({...body, client_request_id}),
      controller.signal, () => {
        if (controller.signal.aborted) return
        activeRun.value = client_request_id
        sessionStorage.setItem(runKey, client_request_id)
        progress.value = '正在处理你的问题…'
      }, event => {
        if (controller.signal.aborted) return
        if (event.type==='reconnecting') {
          progress.value='连接中断，正在恢复…'
          return
        }
        const box = history.value
        const atEnd = box && box.scrollHeight - box.scrollTop - box.clientHeight < 48
        if (event.type === 'progress') progress.value = event.label
        else {
          preview.value = event.type === 'preview' ? event.text : ''
          progress.value = '正在生成回复…'
        }
        if (event.type!=='reset') measure('feedback')
        if (event.type==='preview') measure('text')
        if (atEnd) nextTick(()=>{ box.scrollTop = box.scrollHeight })
      })
    if (controller.signal.aborted) return
    clearRun()
    if (resumeId) {
      // 刷新与重新打开历史遵循同一规则，不重新激活交易类按钮。
      if (res.ok && res.status !== 204) {
        const data = await res.json()
        if (controller.signal.aborted) return
        if (data.continuation) return await loadChat(data.continuation)
      }
      if (continuation) await loadChat(continuation)
      if (request === controller || resumed) append({text:res.status===204?'已停止生成。':'未能恢复上次回复，请查看历史对话。'})
      return
    }
    if (res.status === 204) {
      attempt = undefined
      append({text:'已停止生成。'})
      question.value = text
      return
    }
    if (ReplyTrace) {
      const id = res.headers.get('X-Trace-Id')
      if (id && /^[a-f0-9]{32}$/.test(id)) traceId = id
    }
    if (controller.signal.aborted) return
    if (res.status === 401) {
      await account.restore()
      if (!account.customer) emit('login')
      return
    }
    // 明确收到失败终态后，手动重试需要新编号。网络失败时原样复用旧编号。
    if (attempt && res.headers.get('X-Salegent-Run')==='failed') attempt.id = crypto.randomUUID()
    if (res.status === 503 && res.headers.get('X-Salegent-Assistant')==='paused') {
      pauseAssistant(res,text,transition,traceId)
      return
    }
    if (res.status === 412 || res.status === 422) {
      attempt=undefined
      const err=await res.json()
      if (!controller.signal.aborted) append({text:typeof err.detail==='string'?err.detail:'请重新核对当前条件。'})
      return
    }
    if (res.status === 409) {
      const key = continuation
      if (key) {
        await selectChatAfterConflict(key, text, !!transition)
      } else {
        reset()
        append({text:'这次请求已失效，请核对历史对话后再试。'})
      }
      return
    }
    if (!res.ok) throw new Error()
    const data = await res.json()
    if (controller.signal.aborted) return
    if (typeof data.answer !== 'string') throw new Error()
    attempt = undefined
    if (cartEvent === event) cartEvent = undefined
    savable.value=data.savable
    revision = data.revision
    continuation = data.continuation
    if (continuation) sessionStorage.setItem(sessionKey, continuation)
    resumed = true
    if (!data.preview_active || data.action === 'purchase') {
      for (const msg of messages.value) if (msg.action === 'purchase' && !msg.status) msg.expired = true
    }
    if (data.action === 'login') {
      retry = text
      if (account.customer) await account.restore()
      if (controller.signal.aborted) return
    }
    for (const msg of messages.value) {
      if (msg.recheck) msg.recheck = false
      if ((msg.refund && !msg.note) || msg.paymentReview || msg.cancelTarget || msg.choices || msg.action==='checkout' || msg.status==='added') msg.expired = true
    }
    append({text:data.answer, adjustments:data.adjustments, selectionDeadline:selectionDeadline(res), memory:data.plan_memory, cancelTarget:data.cancel_target, choices:data.order_choices, offer:data.budget_offer, constraints:data.constraints, paymentReview:data.payment_review, refund:data.refund_options, traceId, evidence:data.evidence, products:data.products, ranking:data.ranking, previewFields:data.preview_fields, action:data.action, warning:data.warning})
    measure('feedback')
    if (data.answer) measure('text')
    measure('complete')
    if (data.action !== 'login') reference.value = undefined
  } catch {
    if (controller.signal.aborted) return
    activeRun.value = preview.value = progress.value = ''
    stopping.value = false
    if (resumeId && continuation) await loadChat(continuation)
    append({text:'暂时无法连接购物助手，请稍后重试。', traceId})
    question.value = text
  } finally {
    if (!controller.signal.aborted) {
      pending.value = false
      nextTick(() => input.value?.focus())
    }
  }
}
</script>

<template>
  <button v-if="!visible" class="launcher" aria-label="打开 AI 购物助手" @click="open()"><Icon name="spark"/>AI 购物助手</button>
  <aside v-if="visible" class="shopping-panel" aria-label="AI 购物助手" @keydown.esc="historyOpen ? backToChat() : close()">
    <ChatHistory v-if="historyOpen && account.customer" :current="continuation" @select="selectChat"
      @back="backToChat" @close="close" @removed="key=>{ if (key===continuation) reset() }"/>
    <div class="heading" :inert="historyOpen">
      <span class="mark"><Icon name="spark"/></span><strong>Salegent 购物助手</strong>
      <button v-if="account.customer" :disabled="pending || checkingOut || recording || cart.busy" aria-label="历史对话" @click="historyOpen=true">历史</button>
      <button :disabled="pending || checkingOut || recording || cart.busy" @click="reset">新对话</button>
      <button aria-label="关闭购物助手" @click="close"><Icon name="close"/></button>
    </div>
    <div class="log" :inert="historyOpen" ref="history" role="log">
      <ShoppingPlan v-if="account.customer" :key="account.customer.id+'-'+planRevision+'-'+continuation" :disabled="pending || checkingOut || recording"
        :current="savable" :continuation="continuation" @restore="restorePlan"/>
      <button v-if="earlier" class="link" :disabled="pending" @click="restoreHistory(earlier)">查看更早的对话</button>
      <button v-if="historyFailed" class="link" :disabled="pending" @click="restoreHistory()">历史对话加载失败，点击重新加载</button>
      <div class="intro" v-else-if="!messages.length && !pending">
        <Icon name="spark"/>
        <h2>今天想了解什么？</h2>
        <p>告诉我你的预算和用途，或直接询问订单进度。</p>
        <button v-for="s in suggestions" :key="s" @click="send(s)">{{ s }}<Icon name="next"/></button>
      </div>
      <div v-for="(msg,i) in messages" :key="i" class="bubble" :class="{mine:msg.mine}">
        {{ msg.action === 'purchase' && !msg.expired ? '确认加入购物车 · 1 件' : msg.text }}
        <div v-if="msg.paused && i===messages.length-1 && pausedDraft" class="recovery">
          <button class="buy" :disabled="!!retrySeconds || !question.trim() || pending || recording || cart.busy || checkingOut" @click="send()">
            {{ retrySeconds ? retrySeconds+' 秒后可重试' : question.trim()===pausedDraft.text ? '重试这条消息' : '发送修改后的消息' }}
          </button>
          <div><button @click="close">继续逛商城</button><button @click="navigate('cart')">购物车</button><button @click="navigate('orders')">我的订单</button></div>
        </div>
        <SelectionOptions v-if="msg.adjustments?.length" :options="msg.adjustments"
          :active="i===messages.length-1" :deadline="msg.selectionDeadline"
          :busy="pending || checkingOut || recording || cart.busy"
          @choose="option => send('按选定方案调整：'+option.label+'，其他条件不变，重新推荐一款。',{adjustment_id:option.id})"/>
        <PlanMemoryCard v-if="msg.memory && account.customer" :card="msg.memory" :current="savable"
          :continuation="continuation" :active="i===messages.length-1" :disabled="pending || checkingOut || recording"
          @changed="onPlanChange" @restore="restorePlan"/>
        <template v-if="msg.choices && !msg.expired">
          <button class="product-link" v-for="row in msg.choices" :key="row.order_id" :disabled="pending" @click="selectOrder(i,row)">
            <span>{{row.name}}<small>{{row.day}} · 尾号 {{row.order_id.slice(-8)}}</small></span><Icon name="next"/>
          </button>
        </template>
        <details v-if="msg.constraints?.length" class="constraints">
          <summary>查看各软件的筛选依据</summary>
          <p v-for="row in msg.constraints" :key="row.requirement">{{row.requirement}} · {{row.verified_filter?'单项初筛 '+row.candidates+' 个配置':'未找到已验证的匹配配置'}}</p>
          <small>各项分别统计，最终按交集筛选。初筛不代表整机通过认证。</small>
        </details>
        <RankingEvidence v-if="msg.ranking && msg.products?.length" :ranking="msg.ranking" :shown="msg.products.length"/>
        <button v-for="(p, position) in msg.products" :key="p.sku" class="product-link" @click="emit('product',p.sku)">
          <img v-if="image(p.sku)" :src="image(p.sku)" alt="">
          <span><strong v-if="msg.ranking" class="rank">{{ position + 1 }}.</strong>{{ p.name }}<small>{{ p.brand && !p.name.toLowerCase().startsWith(p.brand.toLowerCase()) ? p.brand + ' · ' : '' }}{{ specs(p, msg.ranking, msg.previewFields) }}</small>
          <b>¥{{ p.yuan.toLocaleString() }} {{ p.stock > 0 ? ' · 可售 ' + p.stock + ' 件' : ' · 暂时缺货' }}</b></span>
          <Icon name="next"/>
        </button>
        <template v-if="msg.action === 'purchase' && msg.products?.length">
          <div v-if="msg.warning" class="result">{{ msg.warning }}</div>
          <div v-if="msg.expired" class="result">旧预览已失效，如需加购请重新核价。</div>
          <div v-else-if="!msg.status || msg.status === 'sending'" class="confirm-row">
            <button class="cancel-add" :disabled="!!msg.status || pending" @click="cancelAdd(msg)">取消</button>
            <button class="buy" :disabled="!!msg.status || pending || cart.busy" @click="confirmAdd(msg)">
              {{ msg.status === 'sending' ? '正在加入…' : account.customer ? '确认加入购物车' : '登录后确认加购' }}
            </button>
          </div>
          <div v-else class="result" role="status">
            {{ msg.status === 'cancelled' ? '已取消，未加入购物车' : msg.note }}
            <ChatCheckout v-if="msg.status==='added' && !msg.expired" :disabled="pending" @working="checkingOut=$event"
              @orders="navigate('orders')" @recover="navigate('recover')" @alternatives="send('按原需求帮我重新推荐一款有货的其他机型')"/>
            <button v-if="msg.recheck && !msg.expired" class="link" :disabled="pending || cart.busy || recording || checkingOut"
              @click="send('重新核对这款商品的配置和价格',{refresh_preview:msg.products[0].sku})">重新核对这款 <Icon name="next"/></button>
            <button v-else-if="msg.status !== 'cancelled'" class="link" @click="navigate('cart')">查看购物车 <Icon name="next"/></button>
          </div>
        </template>
        <ChatCheckout v-else-if="msg.action==='checkout'" :disabled="pending" :expired="msg.expired" @working="checkingOut=$event"
          @orders="navigate('orders')" @recover="navigate('recover')" @alternatives="send('按原需求帮我重新推荐一款有货的其他机型')"/>
        <CancelOrderCard v-else-if="msg.cancelTarget" :key="msg.cancelTarget" :target="msg.cancelTarget"
          :disabled="pending" :expired="msg.expired" @orders="navigate('orders')"/>
        <PaymentReviewCard v-else-if="msg.paymentReview" :key="msg.paymentReview.orderId" :review="msg.paymentReview"
          :disabled="pending" :expired="msg.expired" @created="msg.paymentReview!.ticket=$event" />
        <template v-else-if="msg.refund">
          <RepriceCard v-if="msg.offer && !msg.note && !msg.expired" :offer="msg.offer" :disabled="pending"
            @choose="extra=>send('按我确认的预算重新推荐一款不同配置的电脑，结合之前提到的用途。',{reprice:{nonce:msg.offer!.nonce,extra}})"/>
          <div v-if="msg.note || msg.expired" class="result" role="status">
            {{ msg.note || '这是之前的试算，请重新核对售后资格。' }}
            <button class="link" @click="navigate('orders')">我的订单 <Icon name="next"/></button>
          </div>
          <RefundApplication v-else :key="msg.refund.orderId" :options="msg.refund" :disabled="pending"
            @submitted="refundSubmitted(msg, $event)" @cancel="msg.note = '未提交申请。'"
            @uncertain="msg.note = '未能确认本次申请，请在我的订单核对售后记录。'" />
        </template>
        <button class="link" v-else-if="msg.action" @click="navigate(msg.action)">
          {{ msg.action === 'login' ? '登录后继续' : msg.action === 'cart' ? '打开购物车' : '我的订单' }} <Icon name="next"/>
        </button>
        <template v-for="(fact,n) in msg.evidence" :key="n">
          <small v-if="msg.action === 'purchase' && !msg.expired">{{ fact.text }}</small>
          <a v-if="fact.url && /^https:\/\/((support\.apple|help\.autodesk|www\.autodesk|www\.solidworks|www\.mathworks|dev\.epicgames|docs\.unity3d)\.com|www\.notebookcheck\.net|jdxy\.sjzc\.edu\.cn)\//.test(fact.url) && msg.evidence?.findIndex(e => e.url === fact.url) === n"
             :href="fact.url" target="_blank" rel="noopener noreferrer" class="source">{{ fact.title || 'Autodesk 接口支持表' }}<span v-if="fact.page"> · 第 {{ fact.page }} 页</span> ↗ · 核对于 {{ fact.reviewed }}</a>
        </template>
        <ReplyTrace v-if="ReplyTrace && msg.traceId" :key="msg.traceId" :id="msg.traceId"/>
      </div>
      <div v-if="pending && preview" class="bubble draft">{{ preview }}</div>
      <p v-if="pending" role="status" class="progress">{{ stopping ? '正在停止…' : progress || '正在读取对话…' }}</p>
    </div>
    <div class="composer" :inert="historyOpen">
      <button v-if="reference && messages.length && !pending" class="link" @click="send(suggestions[0])">{{ suggestions[0] }}</button>
      <button v-if="reference" class="reference" aria-label="移除当前引用" @click="reference=undefined">{{ reference.label }} <Icon name="close"/></button>
      <form @submit.prevent="send()">
        <input ref="input" v-model="question" maxlength="500" aria-label="向购物助手提问" placeholder="问商品、订单、物流或售后…" :disabled="pending || historyFailed">
        <button v-if="activeRun" type="button" class="stop" aria-label="停止生成" title="停止生成" :disabled="stopping" @click="stop"><span/></button>
        <button v-else aria-label="发送" :disabled="!!retrySeconds || pending || recording || cart.busy || !question.trim()"><Icon name="next"/></button>
      </form>
      <small>对话在最后一次消息后保留 7 天，相关历史和必要的业务信息会交给 AI 处理。请勿输入密码或验证码。</small>
    </div>
  </aside>
</template>

<style scoped>
.progress{display:flex;align-items:center;gap:8px;margin:8px 0 14px;font-size:13px}
.progress::before{content:'';background:var(--blue);width:7px;height:7px;border-radius:50%}
@media(prefers-reduced-motion:no-preference){.progress::before{animation:pulse 1s ease-in-out infinite alternate}}
@keyframes pulse{to{opacity:.3}}
form .stop{display:grid;place-items:center}
.stop span{width:13px;height:13px;background:white;border-radius:3px}
.recovery{margin-top:12px;white-space:normal}
.recovery .buy{width:100%;padding:10px;border-radius:10px;font-weight:600;font-size:14px}
.recovery .buy:disabled{background:#eef2fc;color:#465a84;cursor:default}
.recovery div{display:flex;justify-content:space-between;margin-top:9px}
.recovery div button{color:var(--blue);font-size:14px;padding:5px 0}

.constraints{margin:10px 0;font-size:13px;color:#42546c;white-space:normal}.constraints summary{cursor:pointer;color:var(--blue)}
.launcher,aside{position:fixed;z-index:40;right:24px;bottom:24px}
.launcher,.mark,form button{background:var(--blue);color:white}
.launcher{padding:14px 21px;font-weight:650;border-radius:30px;box-shadow:0 6px 24px #1948d345}
.launcher:hover{background:#143dc1}
aside{display:flex;flex-direction:column;width:min(410px,95vw);top:16px;bottom:16px;right:16px;background:#f6f8fc;border:1px solid #dce3f2;border-radius:22px;box-shadow:0 16px 56px #17275a33;overflow:hidden}
.heading,form,.reference{display:flex;align-items:center;gap:10px}
.heading{background:white;padding:17px 18px;border-bottom:1px solid var(--line)}
.mark{display:grid;place-items:center;width:32px;height:32px;border-radius:11px}
.heading strong{margin-right:auto}.heading button{white-space:nowrap}.heading{gap:6px}
@media(max-width:390px){.heading strong{font-size:14px}.heading .mark{display:none}}
.heading button,.reference{font-size:13px;color:#556380;padding:5px}
.log{flex:1;overflow:auto;padding:20px;overscroll-behavior:contain}
.intro{margin-top:clamp(4px,10vh,98px)}
.intro>svg{color:var(--blue);width:38px;height:38px}
.intro h2{margin:12px 0 6px;font-size:24px}
p,small{color:var(--muted);font-size:14px}
.intro p{margin:0 0 24px}
.intro button,.product-link{background:white;padding:14px;border:1px solid #e1e7f2;width:100%;border-radius:14px;margin-top:10px;justify-content:space-between;text-align:left;font-size:14px}
.intro button:hover,.product-link:hover{border-color:var(--blue)}
.intro button svg,.link,.product-link b{color:var(--blue)}
.bubble{white-space:pre-line;overflow-wrap:anywhere;background:white;border-radius:4px 16px 16px 16px;padding:13px 15px;margin-bottom:16px;line-height:1.65;width:fit-content;max-width:100%}
.mine{background:var(--blue);color:white;margin-left:auto;max-width:88%;border-radius:16px 4px 16px 16px}
.product-link img{width:56px;height:56px;object-fit:contain}
.product-link span{flex:1}
.rank{color:var(--blue);margin-right:5px}
.confirm-row{display:flex;gap:10px;margin-top:12px}
.confirm-row button{border-radius:12px;padding:11px;font-size:14px}
.cancel-add{background:#f1f4fa;flex:1}
.buy{background:var(--blue);color:white;flex:2;font-weight:600}
.confirm-row button:disabled{opacity:.55;cursor:default}
.source{display:block;margin-top:10px;font-size:12px}
.result{margin-top:12px;font-size:14px}
.link{margin-top:10px;font-weight:600}
.composer{background:white;padding:14px 16px max(14px,env(safe-area-inset-bottom))}
form{border:1px solid #cdd6ed;padding:7px 7px 7px 13px;border-radius:16px}
form:focus-within{border-color:var(--blue)}
form button{width:36px;height:36px;border-radius:12px}
form button:disabled{opacity:.45}
input{outline:none;min-width:0;flex:1}
small{display:block;font-size:12px;margin:6px 0 0}
.reference{color:var(--blue);margin-bottom:6px;overflow-wrap:anywhere}
@media(max-width:760px){aside{inset:0;width:100%;height:100dvh;border:0;border-radius:0}.launcher{right:14px;bottom:16px;padding:11px 15px;font-size:14px}.heading{padding:14px 10px}input{font-size:16px}}
</style>
