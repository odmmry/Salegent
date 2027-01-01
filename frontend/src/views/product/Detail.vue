<script setup lang="ts">
import { useAssistant } from '../assistant/assistant'
const ask = useAssistant()
import { ref, onMounted, computed } from 'vue'
import { money, valueOf } from '../../utils/product'
import type { Group, Variant, Template } from '../../types/product'
import { useAccount } from '../../stores/account'
import { useCart } from '../../stores/cart'
import Icon from '../../components/Icon.vue'

const props = defineProps<{ group: Group; first: Variant; spec: Template }>()
const emit = defineEmits(['close', 'login', 'added'])
const account = useAccount()
const cart = useCart()
const failure = ref('')

async function add() {
  if (!account.customer) return emit('login')
  failure.value = ''
  const ok = await cart.run('POST', selected.value.skuId, selected.value.totalFen, props.group.model.contentVersion)
  if (!dialog.value?.open) return
  if (ok) {
    dialog.value.close()
    emit('added')
  } else {
    failure.value = cart.error
  }
}
const dialog = ref<HTMLDialogElement>()
const selected = ref(props.first),
  image = ref(0)
onMounted(() => dialog.value?.showModal())

// 配置按钮只列出有差异的属性，完整规格随选中项更新。
const differences = computed(() => {
  const variants = props.group.variants
  const changed = props.spec.fields.filter(
    (f) => new Set(variants.map((v) => v.attributes[f.key])).size > 1,
  )
  // 参数足以区分配置时，长料号只在下方的完整规格中显示。
  const specs = changed.filter((f) => f.key !== 'manufacturer_ref')
  const labels = variants.map((v) => JSON.stringify(specs.map((f) => v.attributes[f.key])))
  return new Set(labels).size === variants.length ? specs : changed
})
const fields = computed(() => props.spec.fields.filter((f) => selected.value.attributes[f.key]))
</script>
<template>
  <dialog
    ref="dialog"
    @close="$emit('close')"
    @click.self="dialog?.close()"
    :aria-label="group.model.name"
  >
    <div class="detail">
      <button class="close" aria-label="关闭详情" @click="dialog?.close()"><Icon name="close" /></button>
      <section class="gallery">
        <img :src="group.model.images[image]" :alt="group.model.name" />
        <div v-if="group.model.images.length > 1">
          <button
            v-for="(src, i) in group.model.images"
            :key="src"
            :aria-pressed="image === i"
            @click="image = i"
          >
            <img :src="src" :alt="'图片 ' + (i + 1)" />
          </button>
        </div>
        <small>系列示意图 · 模拟报价与库存</small>
      </section>
      <section class="info">
        <span class="meta">{{ group.model.brand }}</span>
        <h2>{{ group.model.name }}</h2>
        <button class="ask-context" @click="ask($event, {kind:'product',sku:selected.skuId,label:group.model.name})">✦ 问问这款商品</button>
        <div class="price">
          {{ money(selected.totalFen) }}
          <small
            >含运费 · {{ selected.available ? '可售 ' + selected.available + ' 件' : '暂时缺货' }}</small
          >
        </div>
        <h3 v-if="group.variants.length > 1">全部配置</h3>
        <template v-if="group.variants.length > 1">
          <button
            class="variant"
            v-for="v in group.variants"
            :key="v.skuId"
            :aria-pressed="selected.skuId === v.skuId"
            :disabled="cart.busy" @click="selected = v; failure = ''"
          >
            <span>{{
              differences
                .map((f) => (v.attributes[f.key] ? valueOf(v, f) : f.label + '未标注'))
                .join(' / ')
            }}</span>
            <b>{{ v.available ? money(v.totalFen) : '缺货' }}</b>
          </button>
        </template>
        <button class="add-cart" v-if="account.enabled" :disabled="!selected.available || cart.busy" @click="add">
          {{ !selected.available ? '暂时缺货' : account.customer ? '加入购物车' : '登录后加入购物车' }}
        </button>
        <p role="alert" v-if="failure">{{ failure }}</p>
        <h3>商品参数</h3>
        <dl>
          <template v-for="f in fields" :key="f.key"
            ><dt>{{ f.label }}</dt>
            <dd>{{ valueOf(selected, f) }}</dd></template
          >
        </dl>
      </section>
    </div>
  </dialog>
</template>

<style scoped>
.add-cart{margin:20px 0 0;width:100%;padding:13px;background:var(--blue);color:white;border-radius:12px;font-weight:600}
.add-cart:disabled{opacity:.5;cursor:default}
[role=alert]{color:#ac4212}
</style>
