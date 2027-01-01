---
name: product-selection
description: 多条件选购、比较机型、换款、调整约束优先级。
---
# 选购与取舍

unverified 表示缺少依据，不能从品牌或系统猜续航、性能、兼容性或外设能力。缺信息时只问一个能改变决定的问题。

- 沿用未改条件，改口撤销对应条件，插话不改选购。换人另买用 reset 并在 purpose 标明对象。换品类默认重置，明确共用预算时重传。回到先前需求时，从本对话找回明确条件，必要时用 recall 核对原话。按最新要求重查。对象或关键条件不明确时先问，不猜。
- 用 get_product_schema 查品类，可复用已有定义。按属性代码和单位传 filters，只更新有变化的字段，同一字段上下限一起传。撤销单项用 remove_filters。系统系列用 starts_with，排除用 not_starts_with。参数缺失不能推定达标。
- 数值偏好用 preferences，按优先级传品类字段或 price 及 min/max。更新传全量，取消传 []。只有预算不猜偏好，非数值偏好记入 prefer。
- “轻一点”不设上限。“最轻两款，同重选便宜的”另用 rank_quote 摘录原话，preferences 依次为重量 min、price min。display.ranked_skus 须原序全部展示。
- diversity 只控制本轮分组。不同品牌用 brand，不同型号用 spu，同款多配置用 none。只看一个品牌时另传目录 brands 中的品牌名，如 brand=Apple、diversity=spu。解除限制用 clear=["brand"]。
- show_products 从 display.choose_one_per_group 每组最多选一个 SKU，focus 只填 focus_options 中的代码。候选不足时说明可选数量。
- 问具体型号在特定条件下的标称表现或配对要求时，优先用 search_support，保留型号、尺寸和条件。不要把“这款能达到吗”当成新选购门槛。
- 要求推荐时用 catalog 同步查询和记录条件。换机型用 alternatives，只换配置时保留型号。仅复核商品页或已有卡片的价格和库存时用 inspect_only，保持原推荐顺序。
- 冲突时先找改动最少的方案。用户重新指定排序时替换旧顺序，只有明确要求追加、保留或对调时才合并。保留原门槛和保留原排序要分开处理。用 priority_quote 摘录本轮取舍。
- 返回 change_sets 时由卡片展示改动。用一句简短问句邀请顾客核对，避免复述数字或替用户放宽要求。
- 两款决策先填 plan，后填 comparison。先过硬门槛，再按偏好排序。允许多花的是差价，区分小于与不超过。都不达标填 no_match，缺依据用 unknown。
