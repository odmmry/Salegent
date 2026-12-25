# Salegent 评测与复现

[返回项目](../../README.md) · [对话判分代码](../../evaluation/dialogue/eval_chat.py) · [逐题检索结果](../experiments/bge-ablation/catalog.jsonl) · [故障演练记录](../experiments/release/checks.json)

评测分开回答四个问题。证据能否进入候选？助手能否正确选证？用户任务是否按规则完成？接口或进程中断后能否安全恢复？数据来自公开资料、合成样本和本地演练，未使用真实顾客数据。各批次有不同的题集与运行版本。

## 1. 检索能找到全部依据吗？

固定问题、资料范围、候选集和主题重排，只改变召回组合。按题计算前 K 条中的标准证据覆盖率，再对题目等权平均。另计找齐全部标准证据的题数。

| 题集 | 指标 | BM25 | BM25 + BGE + RRF | 找齐题数 |
| --- | --- | ---: | ---: | ---: |
| 96 份资料生成 384 道规格题 | Recall@3 | 86.72% | 90.23% | 309 → 325 |
| 同一套规格题 | Recall@6 | 94.66% | 98.70% | 354 → 374 |
| 32 道有标准依据的软件题 | Recall@3 | 98.44% | 96.88% | 31 → 30 |
| 同一套软件题 | Recall@6 | 100% | 100% | 32 → 32 |

混合组在规格题 Top 6 新增找齐 23 题，原来找齐的另有 3 题退步。软件集 40 道题中的 8 道没有标准证据，不计入召回率。软件题 v25 同时问显卡认证和内存，内存依据从第 3 名移到了第 4 名。取前三条时，混合组反而漏掉一个证据。

[完整实验与反例](56-BGE与主题重排消融.md) · [指标 JSON](../experiments/bge-ablation/metrics.json) · [对照脚本](../../evaluation/rag/eval_bge_ablation.py)

## 2. 后续选证和任务执行可靠吗？

- **软件咨询**　模型拆分问题，按组检索、补查和引用。只有证据集合和回答状态都符合标注才算通过。应答 100/115、需要澄清 26/30、部分回答 5/5，合计 **131/150**。19 道未通过的题保留在[结果文件](../experiments/guide-groups/metrics.json)。该题集也用于迭代，不能当作独立测试集。
- **对话回归**　DeepSeek Flash 在发布验收的一次运行中完成 112 个合成场景、171 轮对话，共报告 340 次模型调用。检查商品约束、原始卡片顺序、动作和响应状态。该次 [112 个场景均通过断言](../experiments/release/chat.json)，不代表每句话都正确或多次运行都通过。[失败复盘](45-公开证据换货与部署验收.md)
- **Skills 对照**　每组 14 条路径、22 条消息，每条路径只跑一次。关闭、常驻、模型按需加载、按需加载加工具后补充四组分别完成 12、14、12、13 条。常驻组比关闭组少调用模型 4 次，总 Token 用量高 2.6%。常驻组开放回答得分仍为 6/8。[评分标准](../experiments/skills/four-way/criteria.md) · [结果与局限](52-Skills四组消融与导购复测.md)

## 3. 工具故障、重复请求和重启

| 观察对象 | 实验条件与结果 | 证据 |
| --- | --- | --- |
| 只读工具并行 | 模拟四项固定等待，串并行交替做 20 对。归档的中位耗时为 184.70 → 61.34 毫秒，每对输出相同。只计执行器耗时。 | [脚本](../../evaluation/harness/bench_harness.py) · [归档](../experiments/harness/bench.json) |
| 部分失败 | 售后资格返回 503，保留其余查询结果。重启后按用户请求重新验权，只补查原订单的缺失项。 | [恢复过程](../agent/34-Agent执行控制与并行查询.md) · [验证程序](../../scripts/checks/check_read_batch.py) |
| 双实例重复请求 | 同机共享 SQLite、Nginx 分流、模拟模型。对 8 个会话逐对发重复请求，启用租约后模型调用从 16 降至 8，两组都写入 8 轮。独立会话吞吐没有提升。 | [故障演练](../deployment/57-Agent双实例与故障演练.md) · [原始结果](../experiments/agent-pair/metrics.json) |
| 业务一致性 | 验证关单事件写入失败时整单回滚、消息服务恢复后补投、重复投递只释放一次库存、支付通知丢失后主动查单。 | [实现](../commerce/33-Redis与订单到期消息.md) · [检查清单](../experiments/release/checks.json) |

## 4. 在项目根目录复核

准备 Python 3.12 与 uv，首次同步需要下载依赖。以下命令不调用付费模型。

```bash
(cd agent && uv sync --frozen)
agent/.venv/bin/python evaluation/rag/eval_guide_groups.py
agent/.venv/bin/python evaluation/harness/bench_harness.py
agent/.venv/bin/python -m pytest -q evaluation/skills/test_skills_report.py
```

复跑检索对照还需要本地 BGE 权重。下面第一条命令会从 Hugging Face 下载并校验指定版本。第二条命令将新结果写入本地 `.tools/raglab/bge-ablation/`，保留原归档。

```bash
./scripts/fetch-embeddings
agent/.venv/bin/python evaluation/rag/eval_bge_ablation.py
```

模型对话回归另需配置模型服务，可能产生费用。[原始评测说明](25-购物助手回归评测.md)描述了早期题集，发布验收的数量以对应归档为准。故障演练会操作临时进程和容器，请按各实验文档在隔离环境运行。
