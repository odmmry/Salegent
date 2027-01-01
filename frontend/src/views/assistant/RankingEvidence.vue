<script setup lang="ts">
import { computed } from 'vue'

export type Ranking = {
  matched: number
  comparable: number
  pages: number
  strategy?: 'store'
  requested: number
  diversity: 'spu' | 'brand' | 'none'
  by: Array<{ field: string; label: string; direction: 'min' | 'max' }>
}

const props = defineProps<{ ranking: Ranking; shown: number }>()
const order = computed(() => props.ranking.by.map(
  key => key.label + (key.direction === 'min' ? '从低到高' : '从高到低')
).join('，相同时按'))
const grouping = { spu: '每个型号只取排名最前的配置', brand: '每个品牌只取排名最前的配置', none: '每个配置独立参与排序' }
</script>

<template>
  <div class="ranking">
    <details>
      <summary>排序依据 · {{ ranking.comparable.toLocaleString() }} 个配置参与比较</summary>
      <div><template v-if="ranking.strategy === 'store'">按查询时的价格和库存，</template><template v-else>本次共查询 {{ ranking.pages }} 页，</template>符合筛选条件的配置有 {{ ranking.matched.toLocaleString() }} 个。{{ grouping[ranking.diversity] }}，各项相同时按商品编号排序。</div>
    </details>
    <p>按{{ order }}。</p>
    <p v-if="ranking.matched > ranking.comparable">另有 {{ ranking.matched - ranking.comparable }} 个配置缺少必要信息，未参与排名。</p>
    <p v-if="shown < ranking.requested">按当前规则只能列出 {{ shown }} 款。</p>
  </div>
</template>

<style scoped>
.ranking{margin-top:12px;padding:11px 13px;border-radius:12px;background:#f1f6ff;color:#304665;font-size:13px;line-height:1.6;white-space:normal}
summary{cursor:pointer;font-weight:600;color:var(--blue)}
details>div{border-bottom:1px solid #d9e4f7;padding:6px 0}
p{margin:4px 0 0}
</style>
