export interface Field {
  key: string
  label: string
  unit: string
  filterable: boolean
  required: boolean
  dataType: 'STRING' | 'CAPACITY' | 'NUMBER' | 'INTEGER' | 'BOOLEAN' | 'ENUM'
  options: string[]
}
export interface Template {
  fields: Field[]
}
export interface Variant {
  skuId: string
  attributes: Record<string, string>
  totalFen: number
  available: number
}
export interface Group {
  model: { contentVersion: number; id: string; name: string; brand: string; images: string[]; category: string }
  variants: Variant[]
}
export interface Storefront {
  categories: { id: string; label: string; template: string }[]
  templates: Record<string, Template>
  groups: Group[]
}
