<script setup lang="ts">
// 仅由开发构建加载。按回复的请求编号取一次轨迹，故障不影响对话或交易。
import { computed, nextTick, onUnmounted, ref } from 'vue'

import { priorityLabel } from './planSummary'

const diversityLabels: Record<string,string> = {spu:'按型号分组',brand:'按品牌分组',none:'保留不同配置'}
const props = defineProps<{ id: string }>()
type Step = { event:string; elapsed_ms?:number; status?:number; [key:string]:unknown }
const steps = ref<Step[]>([])
// 重试命中回执时返回的是原回复，调用次数只统计本次日志。
const calls = computed(() => steps.value.filter(s => s.event === 'salegent_llm_seconds').length)
const loading = ref(false)
const error = ref('')
const panel = ref<HTMLDetailsElement>()
let request: AbortController | undefined
onUnmounted(() => request?.abort())

async function load() {
  if (loading.value || steps.value.length) return
  loading.value = true
  error.value = ''
  const controller = request = new AbortController()
  const timer = setTimeout(() => controller.abort(), 4000)
  try {
    const res = await fetch('http://127.0.0.1:19095/traces/' + props.id, {
      credentials:'omit', referrerPolicy:'no-referrer', signal:controller.signal,
    })
    if (!res.ok) throw new Error()
    const row = await res.json()
    if (!row || row.id !== props.id || !row.steps?.length) {
      error.value = '暂未找到本轮记录，日志可能已过期。'
    } else {
      steps.value = row.steps
    }
  } catch {
    error.value = '无法读取本机追踪服务，请检查 19095 端口。'
  } finally {
    clearTimeout(timer)
    loading.value = false
    await nextTick()
    if (panel.value?.open) panel.value.scrollIntoView({block:'nearest'})
  }
}

const titles:Record<string,string> = {
  skill_loaded:'加载操作手册', skill_unavailable:'操作手册不可用',
  purchase_revision:'商品资料变更', preview_refresh:'重新核对加购卡',
  purchase_target:'确认商品来源', guide_scope:'续接软件咨询', guide_batch:'分组检索', guide_coverage:'逐项核对', guide_unavailable:'资料核对中断',guide_search:'检索厂商资料',guide_cited:'核对引用',software_checked:'软件接口核对', chat_started:'接收请求', salegent_lock_wait_seconds:'等待会话锁', session_loaded:'加载会话',
  history_compacted:'压缩历史', summary_fallback:'摘要降级', receipt_hit:'复用已有回复',
  stream_latency:'流式响应', model_first_text:'模型首段文本',
  model_coordination:'模型进程协调', model_availability:'模型可用性', model_http_error:'模型服务异常', model_input:'组装上下文', salegent_llm_seconds:'调用模型', model_reply:'模型返回',
  selection_options:'试算可行方案', inspection_bound:'绑定唯一商品的实时数据', catalog_incomplete:'商品查询未完成', store_ranking:'商城端排名核验', candidates_ranked:'筛选模型候选集', cancel_preview:'等待确认取消', inference_retry:'模型请求重试', budget_rechecked:'重查退货资格与预算', plan_restored:'恢复选购条件', plan_memory:'长期选购方案', joint_checked:'合并多项软件要求',
  payment_checked:'核对支付流水', facts_resolved:'绑定商品事实', tool_feedback:'交回模型判断', tool_selected:'选择工具', tool_rejected:'拦截工具调用', salegent_tool_seconds:'执行工具',
  repair_result:'补正结果', read_resume_result:'补查结果',
  salegent_account_read_seconds:'账户查询', read_batch:'合并查询', read_checkpoint:'保存未完成项', read_resumed:'恢复未完成项', read_conflict:'发现状态冲突', calls_grouped:'校验并行调用', token_budget:'本轮 Token 预算',
  turn_lease:'会话跨进程协调', catalog_source:'读取商品资料',
  store_request:'访问 Java 商城', catalog_filtered:'筛选商品', category_check:'匹配品类', output_check:'校验回复', selection_rejected:'重新核对选品', display_selected:'确定展示顺序', rendered:'生成回复',
  turn_finished:'本轮结果', session_revision_conflict:'会话版本冲突',
  session_saved:'保存会话', salegent_request_seconds:'请求结束',
}
const reasons:Record<string,string> = {
  refund_preview:'等待确认售后申请', refund_unverified:'未核实收款', order_not_found:'未查到本人订单', orders_unavailable:'订单查询暂不可用',
  payment_unavailable:'渠道账单暂不可用', payment_unverified:'尚未核实平台收款',
  payment_review:'已生成核查结果', SINGLE:'一笔成功交易', EXCESS:'超额收款', LOCAL:'仅商城记录',
  NONE:'未查到收款', PENDING:'核实中', MISMATCH:'账单待核对',
  SUCCESS:'成功', NO_MATCH:'没有匹配', MISSING_INFORMATION:'缺少信息', CONFLICT:'条件冲突',
  UNVERIFIED:'未核实', UNAVAILABLE:'服务暂不可用', CONFIRMATION_REQUIRED:'等待确认', FORBIDDEN:'访问受限',
  no_matches:'没有符合条件的配置', no_alternatives:'没有其他机型', software_no_match:'未找到满足软件条件的配置',
  invalid_citation:'引用不在候选中', software_conflict:'软件要求冲突', missing_interface:'缺少接口信息',
  store_unavailable:'商城数据暂不可用', out_of_stock:'配置缺货',
  missing_position:'需要选择商品', invalid_position:'序号超出范围', requirement_mismatch:'配置不满足当前需求',
  guide_unavailable:'暂时无法核实资料', no_reference:'缺少直接依据', missing_release:'缺少版本', needs_permission:'放宽条件需用户同意',
  invalid_selection:'选择超出候选范围', interface_unverified:'接口待核实', unverified_claim:'未核实的陈述',
  invalid_retry_scope:'超出待查范围', duplicate_catalog:'复用已查商品', missing_cards:'缺少商品卡片',
  missing_citation:'缺少资料引用', citation_shape:'选证格式错误', interrupted:'本轮被中断',
  invalid_args:'参数格式错误', not_allowed:'未通过授权检查', unknown_tool:'未知工具',
  priority_unbound:'优先顺序缺少本轮依据', repeat_with_result:'已有结果，跳过重复查询', duplicate:'重复调用', call_shape:'调用格式错误', answered:'已回答', preview:'等待确认',
  clarify:'需要澄清', empty:'没有匹配结果', login_required:'需要登录', invalid_call:'调用无效',
  text:'自然语言', done:'结束标记', model_error:'模型调用失败', timeout:'超时',
}
const skills:Record<string,string> = {
  'product-selection':'选购与取舍', 'software-compatibility':'软件兼容性', 'purchase-confirmation':'购买确认',
  'order-tracking':'订单跟进', 'payment-investigation':'支付异常调查', 'after-sales':'售后与重选',
}
function describe(s:Step) {
  switch (s.event) {
    case 'read_batch': return (s.parallel?'并行':'单项')+' · 共 '+s.count+' 项 · 未完成 '+s.failed+' 项'
    case 'salegent_account_read_seconds': return ({delivery:'物流',eligibility:'退货资格',refunds:'退款进度',cart:'购物车'} as Record<string,string>)[String(s.part)] + (s.outcome==='success'?' · 已核实':' · 未完成')
    case 'read_checkpoint': case 'calls_grouped': return s.count+' 项'
    case 'read_resumed': return s.pending ? '本次补查 '+s.count+' / '+s.pending+' 项' : s.count+' 项'
    case 'read_resume_result': {
      const outcome = ({completed:'已完成补查',remaining:'已保留待查项',blocked:'未通过范围或身份校验',conflict:'需一起复核'} as Record<string,string>)[String(s.outcome)]
      return [outcome, s.remaining && '剩余 '+s.remaining+' 项'].filter(Boolean).join(' · ')
    }
    case 'repair_result': return ['补正 '+s.count+' 次',s.outcome==='accepted'?'通过后续校验':'停止补正',
        reasons[String(s.reason)] || s.reason].filter(Boolean).join(' · ')
    case 'read_conflict': return '暂不展示售后申请入口，请重新核对'
    case 'token_budget': return (s.outcome==='blocked'?'额度不足，停止请求':s.outcome==='reserved'?'按预估计入':'按模型用量结算')+' · 累计 '+s.spent+' / '+s.limit
    case 'turn_lease': return ({acquired:'已取得 Redis 租约',lost:'原租约已失效，检查提交版本',timeout:'等待超时',fallback:'Redis 不可用，使用本机锁和版本校验',bypass:'重连等待中，使用本机锁和版本校验'} as Record<string,string>)[String(s.outcome)]
    case 'catalog_source': return (s.source==='jvm'?'JVM 本地缓存':s.source==='redis'?'Redis 共享缓存':'MySQL 读取')+' · 价格、库存、上下架实时核对'
    case 'session_loaded': return `版本 ${s.revision} · 历史 ${s.history_turns} 轮 · 已展示 ${s.seen_count} 款`
    case 'model_coordination': return s.outcome==='fallback'?'共享保护暂不可用，已切换到本地保护':'结果已过期，保留当前共享状态'
    case 'model_availability':
      if (s.outcome==='probe') return '本轮检查服务是否恢复'
      if (s.outcome==='recovered') return '模型调用成功，恢复服务'
      return (s.outcome==='paused'?'已暂停模型调用':'已跳过上游请求')+' · '+s.retry_after+' 秒后可重试'
    case 'model_http_error': {
      const hint = s.reason==='balance' ? '模型账户余额不足' : ({
        401:'检查模型凭证',403:'检查模型访问权限',429:'检查请求限额或调用频率',
      } as Record<string,string>)[String(s.status)] || '请检查模型服务'
      return 'HTTP '+s.status+' · '+hint
    }
    case 'skill_loaded': case 'skill_unavailable': {
      const source = s.source==='model' ? '模型选择' : s.source==='tool' ? '工具返回后加载' : s.source==='static' ? '常驻手册' : '读取目录'
      return [skills[String(s.skill)],source,s.event==='skill_unavailable' && '沿用基础规则'].filter(Boolean).join(' · ')
    }
    case 'stream_latency': return s.stage==='text'?'可展示首句 · 从收到请求起':'首个进度或正文 · 从收到请求起'
    case 'model_first_text': return '从本次模型调用起，不含推理内容'
    case 'model_input': return `第 ${s.round} 次 · 带入 ${s.history_turns} 轮 · 裁剪 ${s.dropped_turns} 轮 · ${s.available_tools} 个工具`
    case 'salegent_llm_seconds': return [s.stage === 'summary' ? '摘要模型' : '购物助手',
      s.input_tokens != null && `输入 ${s.input_tokens} / 输出 ${s.output_tokens} Token`,
      s.cached_input_tokens != null && `输入缓存命中 ${s.cached_input_tokens} Token`, s.outcome === 'error' && '失败'].filter(Boolean).join(' · ')
    case 'selection_options': {
      const focus = priorityLabel(s.priority)
      const range = s.max_width && s.width!==s.max_width ? s.width+'–'+s.max_width : s.width || 1
      return s.options+' 套方案 · 调整 '+range+' 项'+(focus ? ' · 优先保留'+focus : '')
    }
    case 'catalog_incomplete': return '已匹配 '+s.matched+' 个配置，未用不完整结果推荐'
    case 'store_ranking': return s.outcome === 'verified' ? '同一库存快照 · 匹配 '+s.matched+' 个配置 · 回传 '+s.retained+' 个'
      : s.outcome === 'legacy' ? '旧版商城，逐页核验' : '未核实完整排名，已停止展示'
    case 'candidates_ranked': return [s.pages && '读取 '+s.pages+' 页',s.preferences && s.preferences+' 项排序偏好',
      typeof s.comparable === 'number'
        ? s.matched+' 个匹配配置 → '+s.comparable+' 个可比较 → 排名前 '+s.retained
        : s.matched+' 个匹配配置 → '+s.retained+' 个候选',s.models && s.models+' 个型号',s.brands && s.brands+' 个品牌',diversityLabels[String(s.diversity)]].filter(Boolean).join(' · ')
    case 'inference_retry': return String(s.reason)
    case 'plan_memory': return s.outcome==='applied'
      ? '沿用 '+s.inherited+' 项 · 临时修改 '+s.changed+' 项 · 去掉 '+s.removed+' 项'
      : ({unbound:'本轮未找到引用，未读取方案',missing:'无有效方案',stale:'版本失效，已拦截',conflict:'选购品类不一致',preview:s.operation==='view'?'仅查看':'等待确认'} as Record<string,string>)[String(s.outcome)]
    case 'plan_restored': return '复用 '+s.fields+' 项条件，重新查价'
    case 'budget_rechecked': return s.outcome==='verified'?'退货资格和试算一致':'原试算已失效'
    case 'joint_checked': return s.requirements+' 项要求 · 保留 '+s.remaining+' 个配置 · '+s.gaps+' 项待核实'
    case 'payment_checked': return [reasons[String(s.verdict)], s.has_refunds && '有关联售后', s.has_ticket && '已有工单'].filter(Boolean).join(' · ')
    case 'tool_feedback': return [s.tool, reasons[String(s.reason)] || s.reason].join(' · ')
    case 'facts_resolved': return [s.products + ' 款商品', s.references + ' 个已绑定字段',
      s.outcome === 'fallback' ? '引用无效，改用卡片字段' : s.requested + ' 个模型引用'].join(' · ')
    case 'tool_selected': case 'salegent_tool_seconds': return [s.round && '第 '+s.round+' 步',s.tool, reasons[String(s.result_status)] || (s.outcome==='error' && '失败')].filter(Boolean).join(' · ')
    case 'store_request': return `${s.status} · ${s.route}`
    case 'catalog_filtered': return [s.attribute_count && s.attribute_count+' 项规格条件', s.inspect_only && '核对配置', s.alternatives && '换款',s.budget_active && '应用预算',
      s.alternatives && `排除旧机型 ${s.excluded} 款`, s.software_check && `核对软件前 ${s.before_software} 个配置`,
      `候选 ${s.candidates} 个配置`].filter(Boolean).join(' · ')
    case 'purchase_revision': return s.changed_fields ? '发现 '+s.changed_fields+' 项配置变化' : '商品资料版本已变化'
    case 'preview_refresh': return s.outcome === 'confirmed' ? '已重新核价，等待顾客确认' : s.outcome === 'blocked' ? '原配置不再适用' : '暂时无法核实'
    case 'purchase_target': {
      const source = ({recommendation:'推荐列表',inspection:'最近核价结果',page:'当前商品页',preview:'原加购卡'} as Record<string,string>)[String(s.source)]
      return source ? source + ' · 第 ' + s.position + ' 款' : '来源不明确，需顾客选择'
    }
    case 'guide_scope': return [s.inherited && '沿用上一轮问题', s.releases === 1 ? '版本明确' : '需确认版本',
      s.platforms === 1 && '平台明确', s.topics && s.topics + ' 个主题'].filter(Boolean).join(' · ')
    case 'guide_unavailable': return ({timeout:'检索超时',revision_changed:'资料版本已变化',invalid_response:'证据未通过校验'} as Record<string,string>)[String(s.reason)] || '知识服务暂不可用'
    case 'guide_batch': return [s.retry ? '补查' : '初查', s.groups+' 项', '累计查询 '+s.reads+' 次',
      '新增 '+s.added+' 段', '正文预估 '+s.tokens+' tokens'].join(' · ')
    case 'guide_coverage': return ['已核实 '+s.covered+'/'+s.groups+' 项', s.gaps ? s.gaps+' 项待核实' : '', s.restored && '找回 '+s.restored+' 个漏项',
      s.more && '其余需求待继续'].filter(Boolean).join(' · ')
    case 'guide_search': return [s.part && ('第 '+s.part+' 项'+(s.retry ? '补查' : '')), s.mode === 'hybrid' ? '关键词 + 向量' : s.mode === 'bm25' ? '仅关键词' : '未匹配',
      s.pool!=null && s.pool+' 段召回',s.supplements ? s.supplements+' 份补充资料' : '',s.topics && s.coverage!=null
        ? '主题覆盖 '+s.before_coverage+'/'+s.topics+' → '+s.coverage+'/'+s.topics
        : s.topics ? s.topics+' 个主题' : '',s.reordered && '已调整排序',s.candidates+' 段候选',s.revision && '版本 '+s.revision].filter(Boolean).join(' · ')
    case 'guide_cited': return s.cited ? '引用 '+s.cited+' 段'+(s.reason==='trimmed'?' · 已排除无关段落':'') : ({outside:'引用超出候选',abstain:'未找到直接依据',
      off_topic:'主题不符',missing_topic:'未覆盖全部问题',redundant:'存在冗余引文'} as Record<string,string>)[String(s.reason)] || '未引用'
    case 'software_checked': return [s.verdict, s.field && `未匹配 ${s.field}`, s.cited ? '有厂商依据' : '未引用'].filter(Boolean).join(' · ')
    case 'category_check': return s.outcome === 'normalized' ? '转换为目录编号' : '品类未识别'
    case 'tool_rejected': return [s.tool, s.field, reasons[String(s.reason)] || s.reason].filter(Boolean).join(' · ')
    case 'output_check': return [s.round && '第 '+s.round+' 步',reasons[String(s.reason)] || s.reason,
      s.outcome === 'filtered' ? '移除未核实说明' : s.outcome === 'retry' ? '要求模型补正' : '已停止补正',
      s.remaining != null && '剩余 '+s.remaining+' 步'].filter(Boolean).join(' · ')
    case 'selection_rejected': return ({sku:'商品不在候选中',ranking:'展示顺序与指定排名不符',group:'未选不同组或缺少品牌',focus:'展示参数不在可用字段内'} as Record<string,string>)[String(s.cause)]
    case 'display_selected': return [`模型提议 ${s.proposed} 个`, `上限 ${s.display_limit} 个`, diversityLabels[String(s.diversity)] || (s.distinct_models && '按型号分组'), `展示 ${s.shown} 个`].filter(Boolean).join(' · ')
    case 'rendered': return s.source === 'model' ? '模型原文' : '程序生成'
    case 'session_saved': return `版本 ${s.revision}`
    case 'session_revision_conflict': return `预期版本 ${s.expected_revision} · 实际 ${s.actual_revision}`
    case 'salegent_request_seconds': return s.status ? 'HTTP ' + s.status : s.outcome
    case 'summary_fallback': case 'history_compacted': return `压缩 ${s.removed} 条历史消息`
    case 'model_reply': return s.kind === 'empty' ? '空回复' : reasons[String(s.kind)]
    default: return [reasons[String(s.reason)] || s.reason, s.cards != null && `${s.cards} 张卡片`,s.action,
      s.outcome === 'timeout' && '超时'].filter(Boolean).join(' · ')
  }
}
const outcomes = computed(() => steps.value.filter(s => s.event==='repair_result' || s.event==='read_resume_result'))

function warning(s:Step) {
  return (s.status || 0) >= 400 || ['stale','paused','skipped','error','timeout','rejected','unknown','failed','retry','fallback','stopped','remaining','conflict','blocked'].includes(String(s.outcome))
    || ['guide_unavailable','session_revision_conflict','summary_fallback','tool_rejected','read_conflict','read_checkpoint'].includes(s.event)
    || (s.event === 'token_budget' && s.outcome === 'blocked') || (s.event === 'read_batch' && Number(s.failed) > 0)
}
</script>

<template>
  <details class="trace" ref="panel" @toggle="panel?.open && load()">
    <summary>
      <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
        <path d="M1 8h3l2-5 4 10 2-5h3" stroke-linejoin="round"/>
      </svg>
      执行轨迹
      <span v-if="steps.length">{{ calls }} 次模型调用</span>
    </summary>
    <div class="body">
      <div v-if="loading" role="status">正在读取本轮轨迹…</div>
      <div v-else-if="error">{{ error }}<button @click="load">重新读取</button></div>
      <div v-else-if="outcomes.length" class="outcomes">
        <div v-for="(s,i) in outcomes" :key="i" :class="{ warn:warning(s) }">{{ describe(s) }}</div>
      </div>
      <ol v-if="steps.length">
        <li v-for="(s,i) in steps" :key="i" :class="{ warn:warning(s) }">
          <strong>{{ titles[s.event] || s.event }}</strong>
          <span v-if="s.elapsed_ms != null">{{ s.elapsed_ms }} ms</span>
          <div>{{ describe(s) }}</div>
        </li>
      </ol>
      <code>{{ id }}</code>
    </div>
  </details>
</template>

<style scoped>
.trace{margin-top:12px;border-top:1px solid var(--line);white-space:normal;color:#536584;font-size:12px}
summary{display:flex;align-items:center;gap:6px;padding:10px 1px 1px;cursor:pointer;color:var(--blue);font-weight:600}
summary::-webkit-details-marker{display:none}
summary:after{content:'';width:6px;height:6px;border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:rotate(45deg);margin:-3px 3px 0 auto}
[open] summary:after{transform:rotate(225deg);margin-top:3px}
span{color:var(--muted);font-weight:400;font-variant-numeric:tabular-nums}
.body{margin-top:9px;background:#f5f8fe;padding:12px;border-radius:12px;max-height:min(39dvh,350px);overflow:auto}
.outcomes{padding:0 0 8px;margin-bottom:10px;border-bottom:1px solid #d9e3f2;font-weight:600;color:#18664e}
ol{list-style:none;padding:0;margin:0}
li{padding:0 0 11px 14px;border-left:1px solid #c8d7f7;margin-left:4px;position:relative}
li:before{content:'';position:absolute;left:-4px;top:6px;width:7px;height:7px;background:#5480ed;border-radius:50%}
li:last-child{border-color:transparent}
strong{font-weight:600;color:#1d3254}
li span{float:right;margin-left:5px}
.warn,.warn strong{color:#a33b0e}
.warn:before{background:#cb541c}
code{display:block;font-size:11px;user-select:all}
button{color:var(--blue)}
</style>
