# Salegent 候选知识库 · 2026-12-21

用浏览器打开[资料浏览.html](资料浏览.html)，可离线搜索标题与正文，查看分块数量和原文出处。可试「黑神话」「4060 Laptop」「重复扣款」。页面内使用关键词搜索，下方命令行支持 BM25、BGE 和 RRF 混合检索。

这批资料供选购、订单咨询与故障排查的离线实验使用。所有记录均待审核，购物助手的正式检索范围保持原状。与原来的 19 份内置软件资料分开计数。

## 统计方式

| 类别 | 资料数 | 分块数 | 来源和粒度 |
|---|---:|---:|---|
| 游戏配置 | 173 | 2,252 | [Steam 商店示例](https://store.steampowered.com/app/2358720/)，每个应用编号一份，保留平台、最低或推荐档位 |
| Steam 软件 | 18 | 252 | 安装空间、内存、显卡等字段，例如 OBS Studio、Blender |
| JetBrains 工具 | 7 | 79 | [安装要求示例](https://www.jetbrains.com/help/idea/installation-guide.html)，按产品保留版本和远程开发条件 |
| 开发与设计软件 | 6 | 41 | [Android Studio](https://developer.android.com/studio/install)、[VS Code](https://code.visualstudio.com/docs/supporting/requirements)、[SketchUp](https://help.sketchup.com/en/sketchup/system-requirements) 和 Docker Desktop 的 [Mac](https://docs.docker.com/desktop/setup/install/mac-install/)、[Windows](https://docs.docker.com/desktop/setup/install/windows-install/)、[Linux](https://docs.docker.com/desktop/setup/install/linux/) 安装说明 |
| Apple 规格 | 25 | 296 | [Apple 技术规格示例](https://support.apple.com/zh-cn/122209)，按产品页整理 |
| Blender 实测 | 307 | 2,342 | [Blender Open Data](https://opendata.blender.org/benchmarks/query/)，按设备名称聚合，记录版本、计算方式、渲染中位分和样本数 |
| 商城问答 | 30 | 30 | 基于现有商城工作流编写的候选 FAQ |
| 商城规则 | 7 | 14 | 每份分为适用条件和例外，命中后回读全文 |
| 合成客服案例 | 18 | 72 | 仅用于测试，每份包含问题、原因、排查、处理四段 |
| **合计** | **591** | **5,378** | 全部按项目真实分块器统计 |

240 个外部来源地址和 9 份项目文档。536 份外部资料中，96 份来自[原有离线快照](../../evaluation/raglab/sources.jsonl)，重新整理时过滤了可能截断的 Wi-Fi 字段、过长值等，保留了 1,305 条。其余 440 份来自本轮新采集。55 份内部资料中，37 份为项目流程整理稿，18 份为合成案例。不能把这些数量解释为独立网页数、已上线知识量或真实客诉量。

## 文件与质量边界

- [products.jsonl](products.jsonl) 含原来的 96 份和新增的 122 份 Steam 游戏资料。仅摘录公开配置字段，中文别名用于搜索。部分游戏有额外的系统、反作弊、设备驱动或 SSD 条件，需要核对原文附注。没有列出的平台不自动视为不支持。
- [official.jsonl](official.jsonl) 含新增的 5 份 Apple 规格和 6 份软件说明。单一网页可能列出多个配置，不能把所有可选项拼成一个在售 SKU。标称续航与实测续航分开处理。
- [benchmarks.jsonl](benchmarks.jsonl) 来源为 11 个版本的聚合结果。一个设备名至少覆盖 5 个不同版本，每条记录至少有 10 次测试。不同后端与不同版本分别保留。中位分保留两位小数。测试次数不能代表独立用户数，未控制功耗和散热，不能用来承诺游戏帧率。不同设备名称也可能指向相近的硬件。每行可通过原始设备名、版本和计算方式核对。
- [store.jsonl](store.jsonl) 的来源指向项目文档。所有涉及支付、库存、退款、物流和个人资格的问题必须再查本人实时业务数据。案例均标记为合成，禁止作为用户事实或政策直接对外使用。
- 每行保留稳定编号、标题、类别、分块类型、主题、快照日期、来源及 SHA-256、正文与附加信息。外部摘要对应原始响应，非网页当前实时内容。原始响应留在本机的 `.tools/collection` 或 `.tools/raglab`，未作为知识正文分发。未经人工核对的样本没有伪造审核人或生效日期。

## 本地复核

在项目根目录运行。首次构建需要本地 BGE 权重，常规校验不需要聊天模型密钥。

```bash
agent/.venv/bin/python scripts/data/knowledge_candidates.py
agent/.venv/bin/python scripts/data/knowledge_candidates.py --build --html
agent/.venv/bin/python scripts/data/knowledge_candidates.py --name 黑神话 --query 推荐显卡
agent/.venv/bin/python scripts/data/knowledge_candidates.py --name '4060 Laptop' --query '5.3.0 OPTIX'
agent/.venv/bin/python scripts/data/knowledge_candidates.py --category case --query 重复扣款
```

脚本复用正式分块器和混合检索函数，向量缓存单独写入 `.tools/knowledge-candidates`。它不写入正式知识数据库。默认取前五条候选，匹配分数只决定阅读顺序。若要核对某个产品，请先按标题限定范围，检查版本、平台和补充条件。文档变更导致校验失败时，先检查相关问答和案例是否仍适用，再更新来源快照。原有消融实验结果不可直接归到这批资料。
