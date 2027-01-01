# Redis 与订单到期消息

[返回概览](../../README.md) · [确认下单与库存预占](17-确认下单与库存预占.md) · [支付核对](18-模拟支付与主动查单.md) · [跨任务演练](../evaluation/32-跨任务选购与验收报告.md)

用户让助手挑一台电脑，接着把两条消息发到不同的 Agent 进程，最后下了单又忘记付款。这个场景串起三个独立的问题。

| 问题 | 解决办法 | 最终校验 |
|---|---|---|
| 每次推荐都要重读整份规格 | JVM 与 Redis 复用当前版本的商品资料 | 同一 MySQL 事务重查版本、销售开关、价格及库存 |
| 两个进程同时处理一段会话 | 本地锁加 Redis 短租约 | SQLite 会话版本与请求回执 |
| 创建订单后消息服务突然离线 | 订单和到期事件同时提交，后台持续投递 | 关单事务检查归属、状态、截止时间，定时扫描补漏 |

## 怎么运行和观察

在项目根目录启动，沿用原来 MySQL 模式的开发环境和模型配置，另需 Docker Compose。已有开发实例时先在原启动终端停止，避免两个服务占用同一端口。

~~~bash
scripts/dev --mysql --middleware >> .tools/dev-assistant.log 2>&1
~~~

单独执行 scripts/infra 可启动容器。Redis 监听本机 16379，RabbitMQ 的 AMQP 端口为本机 15672，未开放管理网页。首次生成的随机口令留在本地 .tools/middleware.env，不随项目提交。重启复用同一文件和 RabbitMQ 数据卷。停止容器可以用 scripts/infra stop。普通 scripts/dev --mysql 仍能独立运行，此时不依赖这两个容器。

~~~bash
scripts/infra ps
scripts/infra exec -T rabbit rabbitmqctl -q list_queues name messages consumers
scripts/mysql-local sql -e 'SELECT attempts,published_at,handled_at FROM expiry_outbox ORDER BY next_attempt DESC LIMIT 10'
curl -s http://127.0.0.1:18081/metrics | grep salegent_turn_leases_total
~~~

启动 python3 monitoring/trace_view.py 后，在商城询问“预算 8000，推荐两台笔记本”。展开开发版的执行轨迹，可看到会话协调结果和商品资料来源。再次查询时通常命中 JVM。Prometheus 规则 AgentTurnLeaseDegraded 监控 Redis 回退、冷却和租约丢失。当前告警接收端在本机。

## 商品资料怎样避免过期覆盖

1. [商品编辑服务](../../backend/salegent-server/src/main/java/com/salegent/service/impl/ProductEditServiceImpl.java) 在保存资料、图片和配置的同一事务中更新目录版本。写入失败时一起回滚。
2. 读目录时，在 MySQL 可重复读事务中取得版本。Java 先看最近一份本地资料，再查带版本的 Redis 键，最后才查询品类、参数模板、机型和 SKU 属性。旧请求即使较晚回填，也只能写旧版本。
3. [CatalogCache](../../backend/salegent-server/src/main/java/com/salegent/cache/CatalogCache.java) 仅在本机保留一份资料，最长 30 秒。Redis 中的旧版本在 240 至 300 秒后过期。缓存未命中时，同一 Java 进程合并并发回填。Redis 访问异常后回源 MySQL，等待 3 秒再试。
4. 改价、预占库存和上下架都不需要删除规格缓存。商品展示时实时关联这些字段，下单时再次核对。直接用 SQL 改静态资料会绕过业务代码，数据导入也需在同一事务内更新 catalog_generation。

[四组缓存压测与失效验证](../evaluation/62-商品目录四组缓存压测.md)分别测了直查、仅 JVM、仅 Redis 和两级缓存，另检查跨进程复用与单进程并发回填。

每次查询仍会访问数据库。小目录下 Redis 的网络和 JSON 开销可能抵消省下的查询。本地目录当前按整体版本更新，不适合直接套用到海量 SKU 和高频资料编辑。

## 多进程会话协调

[TurnLease](../../agent/app/session/lease.py) 对会话标识或首轮请求标识取摘要。Redis 原子获取 65 秒租约，释放时用 Lua 比较持有者，过期的进程无法误删新租约。同一会话等待总预算 45 秒，等不到明确返回繁忙。不同会话独立。

Redis 连接失败时降级到原来的本地锁和 SQLite 版本检查，允许重复推理，但拒绝过期版本覆盖新记录。租约不自动续期。聊天历史、回执和已保存的选购方案仍存 SQLite。多进程共享同一本机文件，尚未支持多台服务器共享完整会话。Redis 中不存客户的聊天正文。

## 超时关单为什么需要两次确认

~~~text
确认下单
  └─ MySQL 事务 ─ 预占库存、移出购物车、写订单、写 expiry_outbox
        ↓ 提交以后
     领取事件并设置 15 秒领取期限
        ↓ 持久化投递，等 RabbitMQ 确认后记录 published_at
     expiry.delay 等待剩余付款时间 → expiry.ready
        ↓ 重新查询订单，并锁住未处理事件
     到期且仍待付款 → 关单、释放预占、记录 handled_at
     已付款、核实中或已关闭 → 不释放库存，记录事件已检查
        ↓ 数据库提交以后
     消费者发送 ACK
~~~

- **发布确认**回答消息是否成功交给 RabbitMQ。投递失败或回执丢失，领取到期后可再次投递。旧发布者不能覆盖后来的领取标记。
- **消费确认**回答业务是否处理完。处理完成但 ACK 丢失时，重复消息查不到未处理事件，不会再次释放库存。识别不了或处理失败的消息进入 expiry.failed，避免无限循环。
- **已发布事件的回执核对**由各实例竞争执行。到期超过 5 秒仍没有回执时，复用消费事务处理，领取者失败后 30 秒可重领。详见[清空队列与回执回滚实验](36-到期事件接管与故障注入.md)。
- **数据库补偿**仍每 30 秒检查超时订单。队列积压、转发失败或支付核实后重新回到待付款时，扫描可以补漏。正常付款期限为 15 分钟。到期消息只提供提醒，最终以数据库和支付状态为准。

[事务写入](../../backend/salegent-server/src/main/java/com/salegent/service/impl/OrderServiceImpl.java) · [事件领取](../../backend/salegent-server/src/main/java/com/salegent/mapper/ExpiryMapper.java) · [投递、确认与消费](../../backend/salegent-server/src/main/java/com/salegent/messaging/ExpiryBroker.java) · [消费事务](../../backend/salegent-server/src/main/java/com/salegent/messaging/ExpiryProcessor.java)

当前只把订单到期接入 RabbitMQ。支付与退款保留原有恢复任务。本轮单节点实验之后补充了[三节点仲裁与批量确认](39-集群切换与消息仲裁.md)。默认本地配置仍为单节点，异常队列需人工检查，事件表未归档。消息可能重复，数据库保障库存只释放一次。混合不同到期时间的消息可能受队头等待影响。

## 如何复测

~~~bash
scripts/check --mysql
scripts/maven -q package -DskipTests
scripts/checks/check-middleware
python3 scripts/checks/check-gateway.py
~~~

[故障脚本](../../scripts/checks/check_middleware.py) 在随机端口创建临时容器、独立 MySQL 库和模拟网关。结束后清理本次临时资源。两个故障测试共用开发日志，需串行。测试缩短了订单期限，单独验证队列时推迟数据库扫描，防止把兜底扫描误算成队列成功。

- 两个 Python 进程争同一租约，验证等待超时和旧进程释放时的持有者检查。
- 重启 Java 进程，确认复用了 Redis。热缓存下改变价格、上下架及目录版本。暂停 Redis，验证 MySQL 回源和缓存恢复。
- 让临时库拒绝插入事件，验证订单、购物车和库存一起回滚。
- 模拟发布确认记录丢失，实际重复投递，检查消费者收到重复事件后库存只恢复一次。
- 支付成功后等到期消息，验证订单仍为已付款。
- 停用测试 RabbitMQ，在离线期间下单，强制结束商城进程。恢复服务后检查待发送事件已处理，订单已超时关闭，预占已释放。

## 本机对照结果

[初测](../experiments/middleware/initial.json) 的 400 次请求中，直查 MySQL 和只用 Redis 的 P95 分别为 8.57 和 13.88 毫秒。这促使我们加入进程内复用。随后在同一台开发机进行两组较长测试，分别启动三个配置。每个配置用 8 个并发请求线程，预热 240 次，再测 1,200 次。每次都验证返回整份目录与基准一致。测试走 Java HTTP 接口，未包含大模型推理。

| 商品目录读取模式 | 第一次请求数/秒 | 第二次请求数/秒 | 第一次 P95 | 第二次 P95 | 每次测试规格模板表读取计数 |
|---|---:|---:|---:|---:|---:|
| MySQL | 1398.6 | 1467.4 | 9.66 ms | 8.97 ms | 1200 |
| Redis + MySQL | 1464.7 | 1395.4 | 8.85 ms | 8.86 ms | 0 |
| JVM + Redis + MySQL | 1793.8 | 1581.2 | 7.40 ms | 8.55 ms | 0 |

[第一次记录](../experiments/middleware/comparison-1.json) · [第二次记录](../experiments/middleware/comparison-2.json)

只用 Redis 的吞吐一次提高、一次降低。两次本地复用都减少了重复解析，端到端接口 P95 也有所下降。表中读取计数来自 MySQL performance_schema 的 spec_template 表，不能推广为所有数据库读取次数。未单测只有 JVM 缓存的场景，因此不能把组合收益全部归给 Redis。

两次队列实验在到期后约 0.10 和 0.24 秒观察到关单。脚本每隔约 250 毫秒轮询一次，特意设置了扫描启动时间，测试结果仅验证到期消息能独立触发关单，不计算线上关单速度提升比例。

## 可以怎样向面试官解释

我把商品读、会话串行化和订单超时拆开验证。第一次直接把商品资料放进 Redis，数据库模板表读取减少了，接口尾延迟反而升高。所以我增加了基于 MySQL 版本号的进程内复用，保留实时查价和查库存。订单消息允许重复投递，用户实际看到的结果由事务保证。我做过一次在消息服务离线时下单、随后强制结束商城进程的实验，恢复后确认只有一次库存释放。
