<script setup lang="ts">
import '../../assets/style.css'
import { ref, computed, provide } from 'vue'
import { useCatalog } from '../../stores/product'
import { money, unique, formatSpec } from '../../utils/product'
import type { Group, Variant } from '../../types/product'
import Icon from '../../components/Icon.vue'
import Account from '../customer/Account.vue'
import Detail from './Detail.vue'

import CartPanel from '../customer/CartPanel.vue'

import ShoppingAssistant from '../assistant/ShoppingAssistant.vue'
import { assistantKey } from '../assistant/assistant'

const assistant = ref<InstanceType<typeof ShoppingAssistant>>()
provide(assistantKey, page => assistant.value?.open(page))

function viewSku(sku: string) {
  const group = shop.data.groups.find(g => g.variants.some(v => v.skuId === sku))
  const first = group?.variants.find(v => v.skuId === sku)
  if (group && first) openDetail(group, first)
  else message.value = '商品信息已更新，请刷新商城。'
}

const accountPanel = ref<InstanceType<typeof Account>>()
const cartPanel = ref<InstanceType<typeof CartPanel>>()
const shop = useCatalog()
shop.load()
const panel = ref(false),
  slide = ref(0)
const featured = computed(() => shop.data.groups.slice(0, 3))
const hero = computed(() => featured.value[slide.value])
const detail = ref<{ group: Group; first: Variant }>()
const checking = ref(false)
const message = ref('')

// 详情按点击时的配置编号重新定位，防止已停售的配置被同款其他配置悄悄替换。
async function openDetail(group: Group, first: Variant) {
  if (checking.value) return
  checking.value = true
  message.value = ''
  const ok = await shop.load(true)
  checking.value = false
  if (!ok) {
    message.value = '暂时无法核对商品状态，请稍后重试。'
    return
  }
  if (!hero.value) slide.value = 0
  const fresh = shop.data.groups.find(g => g.model.id === group.model.id)
  const variant = fresh?.variants.find(v => v.skuId === first.skuId)
  if (fresh && variant) detail.value = { group: fresh, first: variant }
  else message.value = '刚才选择的配置已下架，商品列表已更新，请重新选择。'
}

const unavailable = computed(() =>
  shop.savedOnly && !shop.search && !shop.category ? shop.unavailable : [],
)
const applied = computed(
  () =>
    [shop.brand, shop.budget !== '', shop.stockOnly, ...Object.values(shop.filters)].filter(Boolean)
      .length,
)
function chooseCategory(id: string) {
  shop.category = id
  shop.reset()
}

function browse(saved = false) {
  shop.browse(saved)
  panel.value = false
}
</script>

<template>
  <header>
    <nav>
      <button class="logo" @click="browse()">
        <svg width="33" height="34" viewBox="0 0 34 34" fill="#2357f5" aria-hidden="true">
          <path d="M1 14 11 2h22L23 14zM1 32l10-12h22L23 32z" />
          <path opacity=".5" d="m1 14 22 0 10 6H11Z" /></svg
        >Salegent
      </button>
      <button class="shop" :class="{ active: !shop.savedOnly }" @click="browse()">数码商城</button>
      <label class="search"
        ><Icon name="search" /><input
          type="search"
          aria-label="搜索商品"
          placeholder="搜索商品、品牌或参数"
          v-model="shop.search"
      /></label>
      <button class="ask-shop" @click="assistant?.open()"><Icon name="spark"/>AI 购物助手</button>
      <button class="saved" :class="{ active: shop.savedOnly }" @click="browse(true)">
        <Icon name="heart" />我的收藏{{ shop.saved.length ? ' · ' + shop.saved.length : '' }}
      </button>
      <CartPanel ref="cartPanel" @login="accountPanel?.open()" />
      <Account ref="accountPanel" />
    </nav>
  </header>
  <ShoppingAssistant ref="assistant" @login="accountPanel?.open()" @product="viewSku"
    @cart="cartPanel?.open()" @orders="cartPanel?.open(true, true)" @recover="cartPanel?.open(true, false, true)" />
  <main>
    <div class="update-banner" role="status" v-if="message">
      {{ message }} <button @click="message = ''">知道了</button>
    </div>
    <div v-if="shop.state !== 'ready'" class="empty">
      <span v-if="shop.state === 'loading'">正在加载商品…</span>
      <button v-else @click="shop.load()">商品加载失败，点击重试</button>
    </div>
    <template v-else>
      <section
        v-if="hero && !shop.savedOnly && !shop.search && !shop.category"
        class="hero"
        :class="'slide' + slide"
      >
        <div class="orbit"></div>
        <img :src="hero.model.images[0]" alt="" />
        <div class="copy">
          <div class="eyebrow">精选推荐 <i></i> {{ hero.model.brand }}</div>
          <h1>{{ hero.model.name }}</h1>
          <div class="price">
            {{ money(hero.variants[0].totalFen) }}
            <small>{{
              !hero.variants[0].available ? '暂时缺货' : hero.variants.length > 1 ? '起' : ''
            }}</small>
          </div>
          <button @click="openDetail(hero, hero.variants[0])">
            查看详情 <Icon name="next" />
          </button>
        </div>
        <div class="dots">
          <button
            v-for="(g, i) in featured"
            :key="g.model.id"
            :aria-label="g.model.name"
            :aria-pressed="slide === i"
            @click="slide = i"
          ></button>
        </div>
      </section>
      <h2 v-if="shop.savedOnly">我的收藏</h2>
      <div class="toolbar">
        <div class="categories">
          <button
            v-for="c in [{ id: '', label: '全部商品' }, ...shop.data.categories.filter(c=>shop.data.groups.some(g=>g.model.category===c.id))]"
            :key="c.id"
            :aria-pressed="shop.category === c.id"
            @click="chooseCategory(c.id)"
          >
            {{ c.label }}
          </button>
        </div>
        <div class="actions">
          <button :aria-expanded="panel" @click="panel = !panel">
            <Icon name="tune" />筛选{{ applied ? ' · ' + applied : '' }}
          </button>
          <select v-model="shop.sort" aria-label="排序">
            <option value="">推荐排序</option>
            <option value="asc">价格从低到高</option>
            <option value="desc">价格从高到低</option>
          </select>
        </div>
      </div>
      <section class="filters" v-if="panel">
        <label
          >品牌<select v-model="shop.brand">
            <option value="">全部</option>
            <option v-for="b in unique(shop.scope.map((g) => g.model.brand))" :key="b">{{ b }}</option>
          </select></label
        >
        <label v-for="f in shop.options" :key="f.key"
          >{{ f.label
          }}<select v-model="shop.filters[f.key]">
            <option :value="undefined">全部</option>
            <option v-for="x in f.choices" :key="x" :value="x">{{ formatSpec(x,f) }}</option>
          </select></label
        >
        <label
          >预算上限（元）<input v-model.number="shop.budget" type="number" min="0" placeholder="不限"
        /></label>
        <label class="check"><input type="checkbox" v-model="shop.stockOnly" />只看有货</label>
        <button @click="shop.reset()">清除筛选</button>
      </section>
      <section class="grid">
        <article v-for="{ group, first, count } in shop.matches" :key="group.model.id">
          <button class="card" @click="openDetail(group, first)">
            <img :src="group.model.images[0]" loading="lazy" decoding="async" alt="" />
            <span class="meta">{{ group.model.brand }} · {{ count }} 种配置</span>
            <strong>{{ group.model.name }}</strong>
            <span class="bottom"
              >{{ money(first.totalFen) }}
              <small>{{ !first.available ? '缺货' : count > 1 ? '起' : '' }}</small
              ><Icon name="next"
            /></span>
          </button>
          <button
            class="heart"
            :aria-label="'收藏 ' + group.model.name"
            :aria-pressed="shop.saved.includes(group.model.id)"
            @click="shop.favorite(group.model.id)"
          >
            <Icon name="heart" />
          </button>
        </article>
      </section>
      <section v-if="unavailable.length && !applied" class="unlisted">
        <h3>已下架 · {{ unavailable.length }}</h3>
        <div v-for="item in unavailable" :key="item.id">
          <span>{{ item.name }} · 暂停销售</span>
          <button @click="shop.favorite(item.id)">取消收藏</button>
        </div>
      </section>
      <div class="empty" v-if="!shop.matches.length && (!unavailable.length || applied)">
        {{
          shop.savedOnly && !shop.saved.length
            ? '还没有收藏，点击商品上的爱心即可收藏。'
            : '没有匹配的商品。'
        }}<button @click="browse()">浏览全部商品</button>
      </div>
      <footer>
        展示 {{ shop.matches.length }} 款上架商品 · 图片为系列示意，价格含运费，报价与库存均为模拟数据
        · <a href="/admin/prices">员工入口</a>
      </footer>
    </template>
  </main>
  <Detail
    v-if="detail"
    v-bind="detail"
    :spec="shop.template(detail.group.model.category)"
    @login="accountPanel?.open()"
    @added="cartPanel?.open(false)"
    @close="detail = undefined"
  />
</template>

<style scoped>
.unlisted{padding:20px 24px;margin-top:24px;background:white;border-radius:16px;color:#59637a}
.unlisted h3{margin:0 0 8px}
.unlisted div{display:flex;justify-content:space-between;gap:8px;padding:12px 0;border-top:1px solid #edf0f6}
.unlisted button{white-space:nowrap;color:#2254ee}
</style>

<style scoped>
.update-banner {position:fixed;bottom:24px;left:50%;transform:translateX(-50%);z-index:50;background:#19243b;color:white;padding:14px 20px;border-radius:14px;width:max-content;max-width:90vw}
.update-banner button {color:#b7d6ff;background:none;border:0;cursor:pointer}
</style>
