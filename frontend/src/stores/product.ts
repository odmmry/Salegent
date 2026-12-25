import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { getStorefront } from '../api/product'
import { unique } from '../utils/product'
import type { Storefront } from '../types/product'

/** 在同一个 SKU 上核对所有条件，再按商品展示。默认选中有货的最低价配置。 */
export const useCatalog = defineStore('catalog', () => {
  const data = ref<Storefront>({ categories: [], templates: {}, groups: [] })
  const state = ref<'loading' | 'failed' | 'ready'>('loading')
  const search = ref(''),
    category = ref(''),
    brand = ref(''),
    sort = ref('')
  const filters = ref<Record<string, string>>({})
  const stockOnly = ref(false),
    savedOnly = ref(false)
  const budget = ref<number | ''>('')
  const saved = ref<string[]>([])
  const savedNames = ref<Record<string,string>>({})
  const unavailable = computed(() => saved.value
    .filter(id => !data.value.groups.some(group => group.model.id === id))
    .map(id => ({ id, name: savedNames.value[id] || '已收藏商品' })))

  let storageKey = 'salegent'
  // 只保留本地收藏的款式名称，下架后不再展示过期的价格与配置。
  function rememberNames() {
    const names: Record<string,string> = {}
    for (const id of saved.value) {
      const group = data.value.groups.find(g => g.model.id === id)
      names[id] = group?.model.name || savedNames.value[id] || '已收藏商品'
    }
    savedNames.value = names
    try { localStorage.setItem(storageKey + '.savedNames', JSON.stringify(names)) } catch { /* 仅本页 */ }
  }
  // 游客沿用原收藏。账号切换时先清理当前视图，再按账号读取本机数据。
  function switchOwner(userId?: number) {
    storageKey = userId === undefined ? 'salegent' : 'salegent.user.' + userId
    saved.value = []
    savedNames.value = {}
    try {
      // 品牌迁移时只在新键不存在的情况下继承原收藏，避免清空后又恢复。
      const current = localStorage.getItem(storageKey + '.saved')
      const previous = userId === undefined && current === null ? localStorage.getItem('specpilot.saved') : null
      const ids = JSON.parse(current ?? previous ?? '[]')
      if (Array.isArray(ids)) {
        saved.value = ids.filter(id => typeof id === 'string')
        savedNames.value = JSON.parse(localStorage.getItem(storageKey + '.savedNames') || '{}') ?? {}
        if (previous !== null) localStorage.setItem(storageKey + '.saved', JSON.stringify(ids))
      }
    } catch {
      /* 禁用本地存储时仍可在当前页面收藏 */
    }

  }
  switchOwner()

  function favorite(id: string) {
    saved.value = saved.value.includes(id) ? saved.value.filter((x) => x !== id) : [...saved.value, id]
    rememberNames()
    try {
      localStorage.setItem(storageKey + '.saved', JSON.stringify(saved.value))
    } catch {
      /* 仅本页生效 */
    }
  }
  function template(id: string) {
    const cat = data.value.categories.find((c) => c.id === id)!
    return data.value.templates[cat.template]
  }
  const scope = computed(() =>
    data.value.groups.filter(
      (g) =>
        (!category.value || g.model.category === category.value) &&
        (!savedOnly.value || saved.value.includes(g.model.id)),
    ),
  )
  // 多品类只展示所有类型都开放的公共属性，选定品类后展示专属项。
  const options = computed(() => {
    const templates = new Set(scope.value.map((g) => template(g.model.category)))
    if (!templates.size) return []
    const variants = scope.value.flatMap((g) => g.variants)
    return [...templates][0].fields
      .filter(f => [...templates].every(t=>t.fields.some(item=>item.key===f.key && item.filterable)))
      .map((f) => ({
        ...f,
        choices: unique(variants.map((v) => v.attributes[f.key])).sort((a, b) =>
          a.localeCompare(b, 'zh', { numeric: true }),
        ),
      }))
      .filter((f) => f.choices.length)
  })
  const matches = computed(() => {
    const terms = search.value.toLowerCase().trim().split(/\s+/)
    const rows = scope.value.flatMap((g) => {
      const { brand: b, name } = g.model
      if (brand.value && brand.value !== b) return []
      const variants = g.variants.filter((v) => {
        const text = [b, name, ...Object.values(v.attributes)].join(' ').toLowerCase()
        return (
          terms.every((t) => text.includes(t)) &&
          (!stockOnly.value || v.available > 0) &&
          (budget.value === '' || v.totalFen <= Math.round(budget.value * 100)) &&
          Object.entries(filters.value).every(([k, x]) => !x || v.attributes[k] === x)
        )
      })
      return variants.length ? [{ group: g, first: variants[0], count: variants.length }] : []
    })
    return sort.value
      ? rows.sort((a, b) => (a.first.totalFen - b.first.totalFen) * (sort.value === 'asc' ? 1 : -1))
      : rows
  })
  function reset() {
    filters.value = {}
    brand.value = budget.value = ''
    stockOnly.value = false
  }
  function browse(savedView = false) {
    savedOnly.value = savedView
    search.value = category.value = ''
    reset()
  }
  async function load(silent = false) {
    if (!silent) state.value = 'loading'
    try {
      const catalog = await getStorefront()
      for (const g of catalog.groups)
        g.variants.sort((a, b) => Number(!a.available) - Number(!b.available) || a.totalFen - b.totalFen)
      data.value = catalog
      rememberNames()
      state.value = 'ready'
      return true
    } catch {
      if (!silent) state.value = 'failed'
      return false
    }
  }
  return {
    data,
    state,
    search,
    category,
    brand,
    sort,
    filters,
    stockOnly,
    savedOnly,
    budget,
    saved,
    unavailable,
    favorite,
    switchOwner,
    template,
    scope,
    options,
    matches,
    reset,
    browse,
    load,
  }
})
