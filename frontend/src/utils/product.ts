import type { Variant, Field } from '../types/product'

const currency = new Intl.NumberFormat('zh-CN', {
  style: 'currency',
  currency: 'CNY',
  minimumFractionDigits: 0,
})
export const money = (fen: number) => currency.format(fen / 100)
export function formatSpec(value: string, f: Field) {
  if (!value) return ''
  if (f.dataType==='BOOLEAN') return value==='true'?'支持':'不支持'
  return [value,f.unit].filter(Boolean).join(' ')
}
export const valueOf = (v: Variant, f: Field) => formatSpec(v.attributes[f.key], f)
export const unique = (values: string[]) => [...new Set(values.filter(Boolean))]
