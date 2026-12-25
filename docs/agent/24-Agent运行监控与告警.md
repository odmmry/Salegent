# Salegent 购物助手运行监控

## 本机使用

[Grafana 购物助手仪表盘](http://127.0.0.1:13000/d/salegent/agent) 默认只读。先看采集状态、请求和版本冲突，再对照模型和工具耗时。图表没有数据时先确认时间范围内有真实流量。启动后至少需要两次采样才能计算速率。

在项目根目录运行。首次在其他 Apple Silicon Mac 上安装需要 Homebrew、Python 3 和网络，把第二条命令换成 scripts/monitor --setup。监控进程与商城在两个终端中独立运行。Ctrl+C 只关闭对应的进程组。

```bash
scripts/dev --mysql
scripts/monitor
```

- [Agent 原始指标](http://127.0.0.1:18081/metrics) 使用 prometheus-client。仅供本机采集，前端代理不转发这个路径。
- [Prometheus 采集状态](http://127.0.0.1:19090/targets) 每 5 秒采集一次。[告警规则](http://127.0.0.1:19090/alerts) 每 5 秒计算一次。
- [Alertmanager 告警列表](http://127.0.0.1:19093/) 对同类事件分组，通知发送到本机 19094 端口。已开启恢复通知。没有配置邮件、飞书或其他对外发送渠道。
- 独立安装包、时序数据、Grafana 数据库和随机初始管理密码都在被 Git 忽略的 .tools/monitor 下。不要对外开放这些端口。所有组件同机部署，整台机器离线时本机无法告警。

## 定位一次异常

```bash
tail -f .tools/monitor/alerts.jsonl
grep session_revision_conflict .tools/dev-assistant.log
grep '这里替换成请求编号' .tools/dev-assistant.log
```

当前开发实例将业务服务输出重定向到 .tools/dev-assistant.log。自行启动 scripts/dev 时默认输出到终端。前端请求响应头 X-Trace-Id 对应 JSON 日志的 trace_id。一次真实推理可能产生多条模型和工具日志，Python 传给 Java 商城的请求携带同一编号。只记录阶段、工具名、耗时、结果和冲突版本等排查信息。不要将请求编号、用户身份或原文放到 Prometheus 标签中。

| 告警 | 触发条件 | 优先检查 |
|---|---|---|
| SessionRevisionConflict | 近 5 分钟确认出现过版本不匹配 | 对照 expected_revision 与 actual_revision，检查写入入口、进程数、会话锁范围 |
| AgentOffline | 连续 30 秒采集失败 | 进程、18081 端口、采集配置 |
| AgentTurnLeaseDegraded | 近 5 分钟采集到会话租约降级、丢失或跳过的次数增加 | 检查 Redis 连接、会话竞争和版本冲突 |
| ModelCoordinationDegraded | 近 5 分钟模型额度保护曾退回单进程模式 | 检查 Redis 读写状态，在执行轨迹中查找 model_coordination 的 fallback 事件 |
| ModelBalanceBlocked | 上游明确报告余额不足，额度池仍在等待恢复 | 查看[模型故障与会话恢复](41-模型故障与会话恢复.md)，核对额度及最近的探测结果 |
| ModelFailureRate | 近 5 分钟至少 10 次模型调用，估算失败率超过 20% 持续 30 秒 | 模型调用日志、超时、服务配置 |

会话过期、身份变化和过期回执同样可能返回 HTTP 409，只有 SQLite 条件更新失败后查到当前版本确实不同才会触发冲突告警。指标按进程累计，重启后计数器从零开始。对话成功率按 HTTP 成功返回统计，另看结束原因面板。answered 表示生成答复，empty 表示空结果，login_required 表示需要登录，clarify 表示需要补充信息。统计的是模型执行结果，不含回执回放，无法代替业务质量评测。工具正常返回登录提示、无匹配结果不算运行故障。Token 来自模型供应商报告的 usage，缺少 usage 时不估算。P95 由直方图近似计算。

## 独立验收

```bash
agent/.venv/bin/python monitoring/drill.py
```

演练用临时 SQLite 写入版本 1，再用版本 0 尝试覆盖。独立的采集与通知实例在 19181、19190、19193、19194 上运行，结束时自动退出。看到拒绝写入的 JSON 错误日志和 firing 通知即通过。演练不会向正常监控写入告警。调整规则后重启 scripts/monitor 重新加载。

## 用 Docker Desktop 运行本地监控

在 Mac 上保持商城和 Agent 运行，确认 http://127.0.0.1:18081/metrics 可访问。在项目根目录执行以下命令。只启动监控组件，首次需要联网下载镜像。

```bash
cd monitoring
docker compose up -d
docker compose ps
```

打开 [Grafana 只读仪表盘](http://127.0.0.1:23000/d/salegent/agent)。等待约 15 秒，在 [Prometheus 采集目标](http://127.0.0.1:29090/targets) 查看 salegent 是否为 UP。可在 [Alertmanager](http://127.0.0.1:29093/) 查看告警。与本机版端口和数据独立，两套同时运行会重复采集。

- 浏览器走宿主机端口 23000，Docker 把它映射到 Grafana 容器的 3000。
- Grafana 在 Compose 网络里用 prometheus:9090 查询数据。Prometheus 用 host.docker.internal:18081 访问 Mac 上的 Agent。该配置针对 Docker Desktop。
- Prometheus 依据共用的 rules.yml 判断异常，发给 alertmanager:9093，后者通知 receiver:19094。接收器只在容器网络内开放，日志随容器删除。
- 配置与仪表盘以只读方式挂载。metrics、alerts、grafana 三个命名卷分别保存采样历史、告警管理状态和仪表盘数据库。和本机版不共享历史数据。

在 monitoring 目录练习以下命令。先记录第一条查询返回的采样时间，重建 Prometheus 后在图表里查看重建前的时间段。

```bash
curl 'http://127.0.0.1:29090/api/v1/query?query=timestamp%28up%29'
docker compose up -d --force-recreate prometheus
docker compose logs --tail 20 receiver
```

暂停用 `docker compose stop`，恢复用 `docker compose start`。结束练习用 `docker compose down` 删除这套容器和网络，保留命名卷。再次执行 `docker compose up -d` 会重新挂载。不要添加 `-v`，它会删除这里的命名卷。

## 本机对话追踪

[打开 Trace 调试页](http://127.0.0.1:19095/)。默认跟随最新请求，每 2 秒更新。点击左侧请求锁定查看。本机开发商城的每条新回复下方有「执行轨迹」，展开时按响应头中的编号从 19095 读取该次事件。追踪服务不在线时可以单独重试，不重新发送对话。刷新后恢复的历史消息没有请求编号，请在独立面板按时间查看。生产构建不加载此组件。HTTP 请求失败时也可用 Network 中的 X-Trace-Id 查找，未收到 HTTP 响应时按时间定位。

重新启动时，在项目根目录分别开两个终端。第一个命令替代平常的 scripts/dev 启动方式，已在运行时无需重复启动。

```bash
mkdir -p .tools
scripts/dev --mysql >> .tools/dev-assistant.log 2>&1
```

```bash
python3 monitoring/trace_view.py
```

只在本机调试使用。页面没有账号鉴权，同一台机器上的进程能访问，请勿代理到公网。只读混合日志末尾 1 MiB 中最近 80 条聊天请求，按请求编号聚合白名单事件，无独立数据库。日志截断、进程中断或早期版本的请求可能缺少步骤。限制读取量不会清理原始日志，长期使用需要另外轮转。页面不展示对话原文、凭证、原始工具参数或模型内部推理。编号对应单次 HTTP 请求，同一会话内每轮都有独立编号。

排查时先看读取会话的历史轮数，再看每次实际送入模型的轮数。两者差异可能来自历史压缩或预算裁剪。检查工具选择、Java 接口状态和候选数，再区分模型直接回复与程序生成。HTTP 200 也可能是业务澄清、回执复用或工具拦截。工具耗时包含内部接口耗时。最后检查保存版本，成功生成回复并不保证写入成功。

### 可重复的选购场景

运行 `agent/.venv/bin/python evaluation/dialogue/eval_chat.py --case switch` 复现推荐、购买预览和换款。省略参数可执行[全部 7 个回归场景](../evaluation/25-购物助手回归评测.md)，会消耗已配置模型的额度。

离线测试可执行 `python3 -m unittest discover -s monitoring` 和 `(cd agent && .venv/bin/python -m pytest -q)`。
