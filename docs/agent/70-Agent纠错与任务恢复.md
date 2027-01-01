# Salegent 如何恢复一次没做完的查询

用户说“帮我查上次那笔订单的物流、能否退货和退款记录”。退货资格查到了，另外两项超时。用户接着说“先只看物流，退款等会儿再查”。验收时需要回答三个问题。第二轮到底访问了哪些接口？第三轮还记得查什么吗？切换账号或订单后，会不会继续使用旧任务？

[执行循环](../../agent/app/runtime/loop.py) · [工具注册](../../agent/app/tools/registry.py) · [订单并查与恢复](../../agent/app/runtime/parallel.py) · [负例测试](../../agent/tests/runtime/test_recovery.py) · [对照统计](../experiments/harness/recovery/summary.json)

## 从三轮对话看状态变化

| 顾客操作 | 允许发生的业务读取 | 提交后的待查项 |
| --- | --- | --- |
| 查物流、退货资格和退款记录 | 定位本人唯一订单，再并查三项。物流和退款记录超时 | 物流、退款记录 |
| 只补物流 | 一次物流查询，沿用原订单 | 退款记录 |
| 再查剩下的 | 一次退款记录查询 | 无 |

- 每轮重新校验身份和会话归属。订单号来自已验证的会话，补查工具不接收订单号。多个待查项时，模型必须明确传入本次要查的集合。越界、重复或缺失参数在读取前被拦截。
- 首次失败后，已提交的 SQLite 会话记录保留订单号、待查分支、截止时间、冲突标记和必要的追加预算。普通插话不会消费待查项。每次补查后保留未选中项以及再次失败项，10 分钟截止时间不顺延。只保留当前一笔任务，未提交的当轮进度无法在崩溃后复原。
- 切换目标、登录失效、订单归属校验失败或过期会使旧任务失效。有待查任务时，按日期或历史购买重新定位订单要提供本轮原话片段，后端只与当前消息比对。这能拦截照搬历史请求，仍需模型判断原话的意思。
- 物流和退货资格指向不同订单状态，或退款记录与可退商品冲突时，暂不展示申请卡。整组完整复核前不能用部分成功的结果恢复申请卡。补查只读，不能重放扣款、退货或建单。

## 单次执行怎样纠错

[纠错预算](../../agent/app/runtime/repair.py)把参数格式、卡片交付、引用、事实核对和回答阶段分开计数。每类最多补正一次，总共最多两次，仍受原有四步、时间和 Token 限制。每次重新计算当前可见工具，再与允许修复的动作取交集。未知工具和越权动作直接拒绝。

例如第一次查询已返回三款商品，第二步把 SKU 数组传成数字，第三步只给文字。旧版在参数错误时用完了唯一机会。新版第四步仍能补交卡片。若模型紧接着重复完全相同的目录查询，且仍有待展示的候选，则复用当前结果，要求完成展示。新一轮核价、库存和购买确认仍要重新验证。

开发模式展开聊天回复里的“执行轨迹”，可以看到补正发生在哪一步、剩余步数、已选分支数和最终待查数。轨迹服务按字段白名单展示，不转发用户原话、工具实参或订单回包。指标 `salegent_repair_turns_total` 记录补正后是否通过运行时校验，`salegent_read_resumptions_total` 记录补查尝试的结果。一次补查被拦截又纠正时可以产生两个事件。运行时通过校验只表示结构和业务边界允许，任务正确性要独立判断。

## DeepSeek 小样本对照

在同一批 502 个演示 SKU 上，使用 deepseek-flash 跑 9 个合成场景，每个版本重复两次，共 18 次场景执行、30 轮对话。调用实际聊天接口的进程内 ASGI 路径。Java 商城和 MySQL 提供商品数据，登录身份及订单接口使用可计数的测试替身，每一轮重新从临时 SQLite 加载会话。未测试真实用户、线上流量或网络断线。

| 场景 | 改动前 | 当前版本 | 判分依据 |
| --- | ---: | ---: | --- |
| 选购、排序和指代 | 8/10 | 9/10 | 独立遍历目录，核对分组、排序、商品顺序及后续选择 |
| 订单中断与选择性补查 | 0/4 | 4/4 | 核对接口调用次数、补查范围、订单归属、返回内容和插话期间的动作 |
| 故障注入后恢复商品展示 | 0/4 | 4/4 | 注入错误的模型决策，验证能否复用候选、按顺序返回卡片 |

前两组合计 **8/14 → 13/14**，每版各 26 轮。第三组每版强制注入 10 个决策步骤。旧版提前终止，注入场景没有产生模型用量。新版在注入之后由真实模型完成修正，不能将这 4 次并入全程模型自主决策的通过率。

在订单组里，定位订单从 7 次变为 4 次。两组业务调用范围不同，不能只用总次数评价质量。比如退货资格查询从 5 次变为 6 次，其中包含之前遗漏的必要补查。

### 失败样本与复盘

1. [改动前](../experiments/harness/recovery/baseline.json)的两种续查场景均失败。插话后重新定位了订单，或只要求物流时又查了退款记录。
2. [第一次改动](../experiments/harness/recovery/iteration-1.json)中，连续两类错误后的一次补卡仍给出非法参数。随后缩短了已确定排序时的补正指令，只要求复制已核实的 SKU 数组。
3. [第二次改动](../experiments/harness/recovery/iteration-2.json)出现问候触发历史查单。随后修改历史记录措辞，并给扩大查单范围的工具增加本轮原话约束。
4. [当前版本](../experiments/harness/recovery/current.json)里，一次台式机选购返回的排序条件或分组、数量与期望不符，最终卡片也与全量排名不一致。旧判分只记录了合并原因，无法定位具体参数。后续评测会分别记录字段优先级、方向、分组、数量及排序回执。[额外三种改写](../experiments/harness/recovery/paraphrases.json)均通过，未并入对照，也不能据此宣布该问题消失。

这些用例在开发期间反复使用，覆盖面有限。模型输出存在波动，版本间同时改动了多个环节。这里记录的是复现和回归结果，不能据此估计线上成功率或将变化归因于某个单独组件。

## 复现

在仓库根目录运行以下离线检查。对比工具拒绝缺失轮次、重复记录、注入方式不一致或不同模型的报告。加上 `--strict` 后，当前报告会因一个失败场景退出并返回 1。

```bash
D=docs/experiments/harness/recovery
agent/.venv/bin/python evaluation/dialogue/runtime_report.py "$D/baseline.json" "$D/current.json"
(cd agent && .venv/bin/python -m pytest -q tests/runtime/test_recovery.py)
agent/.venv/bin/python -m pytest -q evaluation/dialogue/test_runtime_audit.py monitoring/test_trace_view.py
node scripts/browser/check-recovery-trace.cjs
```

浏览器检查要求已安装前端依赖、Playwright 和 Chromium。可用环境变量 PW 指向独立安装的 playwright 模块。脚本启动独立 Vite 和无头浏览器，使用合成的轨迹响应验证按需加载与展示。

真实模型复跑会产生 API 费用。仅在已配置模型密钥和模型名称、18080 指向隔离的演示商城时使用。先跑所需子集可以节省调用，去掉 `--cases` 即运行九个固定场景。三种排序改写需另选 `probe_rank_1 probe_rank_2 probe_rank_3`。

```bash
agent/.venv/bin/python evaluation/dialogue/runtime_audit.py --live --port 18080 \
  --cases after_interruption selective_retry --repeat 2 --out /tmp/salegent-recovery.json
```

## 评测器怎样防止“看起来成功”

上表沿用归档时的判分结果。评测器新增的 `--scoring outcome` 是另一套口径。默认 `strict` 仍检查指定工具路径。跨实现对照时，测试端观察本轮实际商品响应和订单接口的读取范围，验证 SKU、价格、库存、配置、订单归属、预览及额外写请求。只打开商品接口，或只查过一个同价但不同配置的商品，都不能证明本轮展示卡片有依据。报告不合并判分口径或版本不同的实验。

[对抗测试](../../evaluation/dialogue/test_outcome_adversarial.py)包括使用正确引用后又说出错误库存、只生成预览却宣称加购、插话时擅查订单、将假设条件句误判为已成交等。文本检查覆盖有限的中文表达，不能替代交易后数据库核对。真实加购后的终态由[独立浏览器测试](69-商城端排序与加购版本校验.md)验证。

```sh
agent/.venv/bin/python -m pytest -q evaluation/dialogue
```

## 设计参考

[LangGraph 的持久化文档](https://docs.langchain.com/oss/python/langgraph/persistence)讨论了避免重复执行已成功的并行节点。Salegent 采用更窄的恢复范围，只保存已提交回合的未完成读取。参考 [OpenAI Agents SDK 的追踪设计](https://openai.github.io/openai-agents-python/tracing/)拆分模型、工具和自定义事件，并对照 [Globex-Agent 的会话持久化与评测目录](https://github.com/Cynica12138/Globex-Agent)整理业务场景。这里沿用现有单 Agent 运行时。
