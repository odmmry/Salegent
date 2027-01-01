"""只由 check-middleware 在独立 Compose 项目和一次性库运行。"""
import json
import os
from pathlib import Path
import secrets
import subprocess
from time import time, sleep

from check_middleware import compose


def exercise(store, stop, bank, database, sql, call, pay, status, wait_for, port):
    project = os.environ['TEST_PROJECT']
    if not (project.startswith('salegent-test-') and database.startswith('paytest_')
            and os.environ.get('SALEGENT_MIDDLEWARE_TEST') == '1'):
        raise RuntimeError("需要隔离的测试容器和临时库")
    namespace = 'probe' + secrets.token_hex(5)
    queue = namespace + '.expiry.delay'

    def query(statement):
        return sql(f'USE {database}; ' + statement).strip()

    def count(condition):
        return int(query('SELECT COUNT(*) FROM expiry_outbox WHERE ' + condition))

    def inventory():
        return int(query("SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1'"))

    def replica(**options):
        return store(SALEGENT_REDIS_ENABLED='false', SALEGENT_RABBIT_ENABLED='true',
                     SALEGENT_RABBIT_NAMESPACE=namespace, SALEGENT_ORDER_PAYMENTSECONDS='18',
                     SALEGENT_ORDER_SWEEPSTARTMS='180000', **options)

    bank()
    primary = replica()
    call('account/register', {'username': 'expiry_probe', 'password': secrets.token_hex(12)})
    query("UPDATE inventory SET on_hand=50 WHERE sku_id='SP-AIR13-1'")
    paid, _ = pay('SUCCESS')
    wait_for(lambda: status(paid) == 'PAID')
    before = inventory()
    orders = []
    for _ in range(9):
        call('cart/SP-AIR13-1', {})
        draft = call('orders/preview', {})['proposalId']
        orders.append(call('orders/confirm/' + draft, {}))
    cancelled = orders.pop()['orderId']
    call('orders/' + cancelled + '/cancel', {})
    wait_for(lambda: count('published_at IS NOT NULL AND handled_at IS NULL') == 10)
    assert inventory() == before + 8
    stop(primary)
    # 确认消息确实还在独立延迟队列，且清空时没有服务可以消费。
    def depth():
        raw = subprocess.check_output(['scripts/infra', '-p', project, 'exec', '-T', 'rabbit',
            'rabbitmqctl', 'list_queues', 'name', 'messages'], text=True, timeout=30,
            env=dict(os.environ, SALEGENT_REDIS_PORT='0', SALEGENT_RABBIT_PORT='0'))
        return int(next(line.split()[1] for line in raw.splitlines() if line.startswith(queue + '\t')))
    assert depth() == 10
    compose('exec', '-T', 'rabbit', 'rabbitmqctl', 'purge_queue', queue)
    assert depth() == 0
    assert int(query("SELECT MIN(deadline) FROM sale_order")) > time()
    print('已强杀原实例，清除 10 条已确认的到期消息，启动两台接管进程')
    rollback = os.getenv('SALEGENT_BREAK_RECEIPT') == '1'
    if rollback:
        victim = orders[0]['orderId']
        query(f"""
            DELIMITER //
            CREATE TRIGGER fail_receipt BEFORE UPDATE ON expiry_outbox FOR EACH ROW
            BEGIN
              IF OLD.order_id='{victim}' AND NEW.handled_at IS NOT NULL THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='injected receipt failure';
              END IF;
            END//
            DELIMITER ;
        """)
    replica()
    replica(SERVER_PORT=port())
    deadline = max(o['deadline'] for o in orders)
    assert time() < deadline + 5, "实例必须在补偿前启动"
    if os.getenv('SALEGENT_EXPECT_GAP') == '1':
        sleep(max(0, deadline + 10 - time()))
        assert count('handled_at IS NULL') == 10 and inventory() == before + 8
        assert all(status(o['orderId']) == 'PENDING_PAYMENT' for o in orders)
        print('BASELINE 超过最后期限 10 秒，8 单仍待付款，10 条事件未处理，普通扫描尚未开始')
        return
    if rollback:
        wait_for(lambda: count('handled_at IS NOT NULL') == 9, seconds=32)
        wait_for(lambda: count(f"order_id='{victim}' AND next_attempt>UNIX_TIMESTAMP()+15") == 1)
        assert status(victim) == 'PENDING_PAYMENT' and inventory() == before + 1
        print('PASS 回执写入失败，关单及释放预占已回滚，其余 9 单正常处理')
        query('DROP TRIGGER fail_receipt')
    wait_for(lambda: count('handled_at IS NOT NULL') == 10, seconds=42)
    assert count('attempts=1') == 10
    assert status(paid) == 'PAID' and status(cancelled) == 'CLOSED'
    assert inventory() == before
    assert query("SELECT COUNT(*) FROM sale_order WHERE status='CLOSED' AND close_reason='TIMEOUT'") == '8'
    assert query("SELECT COUNT(*) FROM sale_order WHERE close_reason='CUSTOMER'") == '1'
    assert all(status(o['orderId']) == 'CLOSED' for o in orders)
    delays = list(map(int, query('SELECT handled_at-deadline FROM expiry_outbox JOIN sale_order USING(order_id) ORDER BY 1').split()))
    assert min(delays) >= 5
    result = dict(purged=10, replacements=2, timeout=8, paid=1, cancelled=1,
                  reserved_delta=inventory()-before, event_lag_seconds=delays)
    if rollback:
        assert max(delays) >= 35 and sum(t >= 35 for t in delays) == 1
        result['receipt_rollback'] = True
    print('PASS 双进程接管', result)
    Path('.tools/takeover-report.json').write_text(json.dumps(result, indent=2) + '\n')
