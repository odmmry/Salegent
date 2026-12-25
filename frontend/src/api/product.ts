import type { Storefront } from '../types/product'
import { request } from '../utils/request'

/** 用户端商品浏览接口。 */
export function getStorefront() {
  return request<Storefront>('/user/product/storefront')
}
