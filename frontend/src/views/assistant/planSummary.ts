import { useCatalog } from '../../stores/product'
import { formatSpec } from '../../utils/product'
// 两处确认入口共用同一份条件摘要，避免漏掉排除条件和软件版本。
export function priorityLabel(value:unknown) {
  const order = Array.isArray(value) ? value : typeof value==='string' ? value.split(',') : []
  const fields = Object.values(useCatalog().data.templates).flatMap(t=>t.fields)
  return order.map(key=>key==='budget_yuan' ? '预算上限' : fields.find(f=>f.key===key)?.label ?? key).join(' → ')
}
export type Conditions = Record<string,any>
export type MemoryCard = {
  operation:'apply'|'view'|'save'|'forget'
  conditions: Conditions
  version: string|null
  inherited?:string[]
  changed?:string[]
  removed?:string[]
}
export function summary(data:Conditions) {
  const order=priorityLabel(data.priority)
  const store = useCatalog().data
  const category = store.categories.find(c=>c.id===data.category)
  const ops:Record<string,string> = {eq:'=',gte:'≥',lte:'≤',gt:'>',lt:'<',in:'属于',contains:'包含',starts_with:'以此开头',not_starts_with:'排除此前缀'}
  const filters = (data.filters??[]).map((c:Conditions)=>{
    const f = category && store.templates[category.template]?.fields.find(x=>x.key===c.field)
    const value = Array.isArray(c.value)?c.value.join('、'):String(c.value)
    const display = f?.dataType==='CAPACITY' ? value+' GB' : f ? formatSpec(value,f) : value
    return [f?.label??c.field,ops[c.operator],display].join(' ')
  })
  const preferences = (data.preferences??[]).map((p:Conditions)=>{
    const f = category && store.templates[category.template]?.fields.find(x=>x.key===p.field)
    return (p.field==='price'?'价格':f?.label??p.field)+(p.direction==='min'?'越低越好':'越高越好')
  })
  return [category?.label??data.category,data.brand && '品牌 '+data.brand,...filters,
    preferences.length>0 && '排序偏好 '+preferences.join(' → '),
    data.excluded_skus?.length && "排除原购配置",data.budget_yuan!=null && '预算 '+data.budget_yuan+' 元',
    order && '冲突时优先保留 '+order,
    ...[data.software,...(data.also_required||[])].filter(Boolean).map(s=>[s.product,s.year||s.release,s.feature].filter(Boolean).join(' '))
  ].filter(Boolean).join(' · ')
}
