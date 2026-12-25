# 从电脑扩展到智能手表

这是 Salegent 的第二个商品领域。默认电脑目录有 8 款、22 个 SKU。在原始目录上加装样本后共有 11 款、28 个 SKU。价格与库存只用于本机演示，FIT 4 Pro 海岛蓝初始库存为零，用来验证缺货过滤。

## 从一个顾客问题开始

> 我的手腕是 12.5 厘米，预算 1500，帮我找两款表体不超过 40 克的智能手表，要有心率监测。

1. Agent 用 `get_product_schema` 查询智能手表的可筛选字段、类型和单位。12.5 厘米换算成 125 毫米。
2. `catalog` 查询时要求同一 SKU 满足 `wrist_min_mm ≤ 125 ≤ wrist_max_mm`、`case_weight_g ≤ 40`、`heart_rate = true`，并核对预算与可售量。FIT 4 风信紫符合，幻影银的腕围下限为 130 毫米。按系列合并不同表带的范围会误选。
3. 本地实测 `show_products` 展示了 FIT 4 风信紫和 GT 6 41 mm。报价或库存变更会影响结果。
4. 新会话只问“华为 WATCH GT 6 41 毫米那款，如果开着常亮能撑一周吗？”时，应该查询产品 FAQ。首次实测错误地尝试复核不存在的商品卡片。调整工具说明、选购 Skill 及空目标反馈后，同一问题复测经过 `search_support → cite_guide`，取到了常亮可达 5 天、常规可达 7 天的资料。

## 哪些地方需要改动

- [商品数据](catalog.json) 定义 11 个属性，复用屏幕尺寸，另设允许小数的表体净重、不同条件的续航、腕围上下限等。实际数据通过后台管理接口写入。沿用现有表结构、Java 筛选、前端商品页和 Agent 工具，无需增加手表专用的分支。
- [产品 FAQ](faq.json) 记录 8 条配对、腕围、续航等资料。商品配置针对可比较的数值和选项，FAQ 补充型号差异与使用条件。最低系统版本只能用于初筛，不能保证手机上的所有功能可用。
- 新品类暴露了“按需求选购”和“问指定型号知识”的混淆。通用工具说明和可恢复反馈需要调整，详见 [选购 Skill](../../agent/app/skills/product-selection/SKILL.md)、[商品查询](../../agent/app/tools/catalog.py) 和 [资料查询](../../agent/app/tools/support.py)。新品类仍需核对资料、明确字段语义和补充场景测试。

## 本地复现

从仓库根目录运行。使用已初始化的 MySQL 商城、知识服务及构建任务。仅在演示库执行写入。开发环境提示输入管理员密码，Docker 演示环境读取本地初始化配置。

```bash
# 离线检查数据结构
agent/.venv/bin/python scripts/data/seed_wearables.py
# 已有样本时只验收，无需调用对话模型
agent/.venv/bin/python scripts/data/seed_wearables.py --check
# 新环境首次导入时按实际运行方式选择一条
agent/.venv/bin/python scripts/data/seed_wearables.py --apply --check
agent/.venv/bin/python scripts/data/seed_wearables.py --port 15173 --apply --check
```

导入会下载并[校验图片](images.json)、上架新商品、核对新建 FAQ 的构建预览并发布。已有同编号商品和已占用的文档槽位会跳过，操作分多个请求完成。中断后请在工作台核对上架状态和待发布任务。隔离测试中的简化手表模板与本样本字段不同，若同名冲突，脚本会停止。

[组合筛选](checks.json) 直接提交结构化条件，核对返回的 SKU 集合。[检索样例](retrieval.json) 用 8 条不同问法检查目标 FAQ 的位置。2026-12-22 两套本地环境均通过 7 组筛选，FAQ 首位命中 5/8，前三命中 8/8。样本只覆盖上述产品，不能推算线上问答准确率。两条真实对话单独观察工具轨迹，未计入这些数字。

## 厂商资料

依据华为中国 [WATCH FIT 4](https://consumer.huawei.com/cn/wearables/watch-fit4/specs/)、[WATCH FIT 4 Pro](https://consumer.huawei.com/cn/wearables/watch-fit4-pro/specs/) 和 [WATCH GT 6](https://consumer.huawei.com/cn/wearables/watch-gt6/specs/) 规格页整理。FAQ 的 models 对应商品的 slug。资料于 2026-12-22 核对，计划于 2027-06-22 到期复核。续航是特定测试条件下的标称值。图片按系列展示，仅用于本机演示，公开发布前需确认授权或替换。
