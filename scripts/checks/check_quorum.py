"""用真实确认单验证换主前后的订单、消息、库存，不使用外部支付。"""
import json
from pathlib import Path
import secrets
from time import monotonic, sleep, time
from quorum_lab import cluster, eventually


def exercise(store, stop, bank, database, sql, call, pay, status):
    if not database.startswith('paytest_') or not __debug__:
        raise RuntimeError("仅允许独立测试库并且必须启用断言")

    def query(statement):
        return sql(f'USE {database}; ' + statement).strip()

    def scalar(statement):
        return int(query('SELECT ' + statement))

    def reserved():
        return scalar("reserved FROM inventory WHERE sku_id='SP-AIR13-1'")

    def receipt(where):
        return scalar('COUNT(*) FROM expiry_outbox WHERE ' + where)

    def buy():
        call('cart/SP-AIR13-1', {})
        draft = call('orders/preview', {})
        order = call('orders/confirm/' + draft['proposalId'], {})
        assert order['status'] == 'PENDING_PAYMENT'
        return order['orderId']

    def ready(node, replicas):
        queues = lab.queues(node)
        if set(queues) != {'delay', 'ready', 'failed'}:
            return False
        if not all(q['type'] == 'quorum' and len(q['members']) == 3 and len(q['online']) == replicas
                   and q['leader'] in q['online'] for q in queues.values()):
            return False
        return queues

    bank()
    with cluster() as lab:
        addresses = ','.join('127.0.0.1:' + str(p) for p in lab.ports.values())
        app = store(SALEGENT_RABBIT_ENABLED='true', SALEGENT_RABBIT_ADDRESSES=addresses,
                    SALEGENT_RABBIT_QUORUM='true', SALEGENT_RABBIT_PASSWORD=lab.password,
                    SALEGENT_RABBIT_NAMESPACE='lab', SALEGENT_REDIS_ENABLED='false',
                    SALEGENT_ORDER_PAYMENTSECONDS='28', SALEGENT_ORDER_SWEEPSTARTMS='300000')
        try:
            call('account/register', {'username':'quorum_buyer','password':secrets.token_hex(12)})
            query("UPDATE inventory SET on_hand=500 WHERE sku_id='SP-AIR13-1'")
            initial = eventually(lambda: ready('mq1', 3), seconds=25)
            leader = initial['delay']['leader'].split('@')[1]
            print('已核实每条队列 3 个在线副本，延迟队列主节点', leader)
            paid, _ = pay('SUCCESS')
            eventually(lambda: status(paid) == 'PAID')
            base = reserved()
            cancelled = buy()
            call('orders/' + cancelled + '/cancel', {})
            before = [buy() for _ in range(16)]
            eventually(lambda: receipt('published_at IS NOT NULL AND handled_at IS NULL') == 18)
            assert reserved() == base + 16
            assert scalar('MIN(deadline) FROM sale_order') > time()
            live = [n for n in lab.nodes if n != leader]
            lab.kill(leader)
            begin = monotonic()
            after = [buy() for _ in range(8)]
            eventually(lambda: receipt('published_at IS NOT NULL') == 26, seconds=35, interval=.1)
            new_confirm_ms = round((monotonic()-begin)*1000)
            remaining = eventually(lambda: ready(live[0], 2))
            new_leader = remaining['delay']['leader'].split('@')[1]
            assert new_leader != leader
            print('PASS 主节点被强杀，余下两节点选主，新增 8 单确认发布，用时 ms', new_confirm_ms)
            eventually(lambda: receipt('handled_at IS NOT NULL') == 26)
            assert status(paid) == 'PAID' and status(cancelled) == 'CLOSED'
            assert reserved() == base and scalar("COUNT(*) FROM sale_order WHERE close_reason='TIMEOUT'") == 24
            assert len(set(before + after)) == 24
            lag = scalar('MAX(handled_at-deadline) FROM expiry_outbox JOIN sale_order USING(order_id)')
            log = Path('.tools/quorum-test.log')
            def lines(label):
                return log.read_text(errors='ignore').count('expiry_queue ' + label)
            assert lines('recovered') == 0 and lines('processed') == 26
            print('PASS 换主前后 26 个事件均由队列消费，24 单到期，已付与已取消各 1 单保持原状态')

            # 保留单节点。原 26 笔均已完成，只检查故障期间新写入的订单。
            lab.kill(new_leader)
            outage = monotonic()
            backlog = 160
            assert len({buy() for _ in range(backlog)}) == backlog
            sleep(4)
            pending = receipt('published_at IS NULL AND handled_at IS NULL')
            assert pending == backlog and reserved() == base + backlog
            assert receipt('handled_at IS NOT NULL') == 26
            outage_ms = round((monotonic()-outage)*1000)
            print('PASS 失去多数派，160 张订单和待发布事件已落库，未误记发布成功')
            # 恢复一台，3 个成员中有两台在线。计入容器启动和重试等待。
            start = monotonic()
            lab.restart(new_leader)
            eventually(lambda: receipt('published_at IS NOT NULL OR handled_at IS NOT NULL') > 26, seconds=55)
            first_ms = round((monotonic()-start)*1000)
            eventually(lambda: receipt('published_at IS NULL AND handled_at IS NULL') == 0, seconds=65)
            drain_ms = round((monotonic()-start)*1000)
            assert eventually(lambda: ready(new_leader, 2))
            print('PASS 恢复多数派至首笔和全部积压事件确认或处理，用时 ms', first_ms, drain_ms)
            lab.restart(leader)
            final = eventually(lambda: ready(new_leader, 3), seconds=55)
            eventually(lambda: receipt('handled_at IS NOT NULL') == 26 + backlog, seconds=60)
            assert scalar('COUNT(*) FROM sale_order') == 26 + backlog
            assert scalar("COUNT(*) FROM sale_order WHERE close_reason='TIMEOUT'") == 24 + backlog
            assert status(paid) == 'PAID' and status(cancelled) == 'CLOSED'
            assert reserved() == base and scalar('COUNT(*) FROM cart_item') == 0
            assert final['failed']['messages'] == 0 and not lines('parked')
            assert lines('processed') + lines('recovered') == 26 + backlog
            result = dict(nodes=3, replicas=3, payment_seconds=28, ordinary_scan_start_seconds=300,
                          leader_loss=dict(before=18, after=8, new_publish_ms=new_confirm_ms,
                                           max_lag_s=lag, broker_processed=26, recovered=0),
                          majority_loss=dict(outage_ms=outage_ms, pending=pending,
                                             first_ms=first_ms, all_ms=drain_ms),
                          final=dict(online=3, orders=26+backlog, timeouts=24+backlog, paid=1, cancelled=1,
                                     published=receipt('published_at IS NOT NULL'),
                                     retried=receipt('attempts>1'), processed=lines('processed'),
                                     recovered=lines('recovered'), duplicates=lines('duplicate_or_unknown'),
                                     reserved_delta=reserved()-base, parked=lines('parked')))
            print('PASS', json.dumps(result))
            Path('.tools/quorum-report.json').write_text(json.dumps(result, indent=2)+'\n')
        finally:
            stop(app)
