"""隔离容器里运行商城入口。通过数据库锁定位正在处理下单的真实进程再强停。"""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
from time import monotonic, sleep

from quorum_lab import docker, eventually

ROOT = Path(__file__).resolve().parents[2]
JAR = ROOT / 'backend/salegent-server/target/salegent-server-0.1.0.jar'
CONFIG = ROOT / 'infra/stack/default.conf'


def exercise(stack, folder):
    group = 'salegent-ingress-' + secrets.token_hex(6)
    docker('network', 'create', group)
    stack.callback(docker, 'network', 'rm', group)

    def launch(name, image, options, command, env):
        args = [part for key in env for part in ['-e', key]]
        cid = docker('run', '-d', '--pull=never', '--network', group, '--name', group + '-' + name,
                     *options, *args, image, *command, env={**os.environ, **env})
        stack.callback(docker, 'rm', '-fv', cid)
        return cid

    password = secrets.token_hex(24)
    mysql = launch('db', 'mysql:8.4', ['--network-alias', 'mysql'], ['--skip-log-bin', '--skip-name-resolve'],
                   {'MYSQL_ROOT_PASSWORD': secrets.token_hex(32), 'MYSQL_DATABASE': 'shop',
                    'MYSQL_USER': 'shop', 'MYSQL_PASSWORD': password})
    cmd = ['docker', 'exec', '-i', mysql, 'sh', '-c',
           'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -h127.0.0.1 -uroot -Ns --unbuffered --default-character-set=utf8mb4 shop']

    def sql(statement):
        return subprocess.check_output(cmd, input=statement + ';\n', text=True, timeout=20,
                                       stderr=subprocess.DEVNULL).strip()

    eventually(lambda: sql('SELECT 1') == '1', seconds=75, interval=1)
    for path in sorted((ROOT / 'backend/sql').glob('[0-9]*.sql')):
        sql(path.read_text())
        if path.name == '001_catalog.sql':
            sql(subprocess.check_output([sys.executable, 'scripts/data/seed_catalog.py'], text=True))
    env = dict(SERVER_ADDRESS='0.0.0.0', SPRING_PROFILES_ACTIVE='mysql', SPRING_DATASOURCE_USERNAME='shop',
               SPRING_DATASOURCE_URL='jdbc:mysql://mysql:3306/shop?sslMode=REQUIRED&characterEncoding=UTF-8',
               SPRING_DATASOURCE_HIKARI_MAXIMUMPOOLSIZE='1', SPRING_DATASOURCE_HIKARI_CONNECTIONTIMEOUT='1000',
               SALEGENT_DB_PASSWORD=password, SALEGENT_JWT_KEY=base64.b64encode(secrets.token_bytes(32)).decode(),
               SALEGENT_GATEWAY_KEY=secrets.token_hex(32), SALEGENT_TRACKING_KEY=secrets.token_hex(32),
               SALEGENT_TRACKING_INTERVAL_MS='2592000000', SALEGENT_GATEWAY_WORKER='false',
               SALEGENT_RABBIT_ENABLED='false', SALEGENT_REDIS_ENABLED='false', SALEGENT_COOKIE_SECURE='false')
    service = folder / 'service.jar'
    shutil.copyfile(JAR, service)
    service.chmod(0o644)
    stores = {}
    for i in range(3):
        cid = launch('shop' + str(i), 'eclipse-temurin:21-jre',
                     ['--network-alias', 'store', '--user', '10001', '-v', f'{service}:/service.jar:ro'],
                     ['java', '-XX:ActiveProcessorCount=2', '-Xmx240m', '-jar', '/service.jar'], env)
        host = docker('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', cid)
        stores[host] = cid

    # 只在测试中加入上游跟踪头，不将容器地址暴露给商城用户。
    config = folder / 'probe.conf'
    config.write_text(CONFIG.read_text().replace('    listen 80;',
        '    listen 80;\n    add_header X-Probe-Upstreams $upstream_addr always;'))
    nginx = launch('web', 'nginx:alpine', ['-v', f'{config}:/etc/nginx/conf.d/default.conf:ro',
                   '-p', '127.0.0.1::80'], [], {})
    port = int(docker('port', nginx, '80/tcp').rsplit(':', 1)[1])
    cookie = ''

    def send(path, body=None):
        nonlocal cookie
        conn = HTTPConnection('127.0.0.1', port, timeout=22)
        try:
            conn.request('GET' if body is None else 'POST', '/api/user/' + path,
                         None if body is None else json.dumps(body), {'Content-Type':'application/json', 'Cookie':cookie})
            res = conn.getresponse()
            if res.getheader('Set-Cookie'):
                cookie = res.getheader('Set-Cookie').split(';')[0]
            hops = [s.strip().split(':')[0] for s in res.getheader('X-Probe-Upstreams', '').split(',')]
            raw = res.read()
            data = json.loads(raw) if 'application/json' in res.getheader('Content-Type', '') else {}
            return res.status, hops, data, res.getheader('Retry-After')
        finally:
            conn.close()

    def request(path, body=None):
        code, hops, result, _ = send(path, body)
        assert code == 200 and result['code'] == 1 and (body is None or len(hops) == 1), (path[:12], code)
        return result['data']

    def reachable(n):
        seen = set()
        for _ in range(9):
            status, hops, _, _ = send('product/storefront')
            if status == 200 and hops[-1] in stores:
                seen.add(hops[-1])
        return len(seen) == n

    try:
        eventually(lambda: reachable(3), seconds=47, interval=1)
        assert sql("SELECT COUNT(DISTINCT SUBSTRING_INDEX(host,':',1)) FROM information_schema.processlist WHERE user='shop'") == '3'
    except (TimeoutError, AssertionError):
        for cid in stores.values():
            for line in docker('logs', '--tail', '120', cid).splitlines():
                if 'Caused by:' in line or 'HikariPool-' in line:
                    print(line.replace(password, '***')[:145])
        raise
    print('PASS 同一 Nginx 入口可访问 3 个商城容器')
    request('account/register', dict(username='ingress_test', password=secrets.token_hex(12)))
    request('cart/SP-AIR13-1', {})
    proposal = request('orders/preview', {})['proposalId']
    route = 'orders/confirm/' + proposal
    snapshot = """SELECT (SELECT COUNT(*) FROM sale_order),
            (SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1'),
            (SELECT COUNT(*) FROM cart_item)"""
    assert sql(snapshot) == '0\t0\t1'
    with ThreadPoolExecutor(1) as pool, subprocess.Popen(cmd, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as txn:
        txn.stdin.write("BEGIN; SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1' FOR UPDATE;\n")
        txn.stdin.flush()
        assert txn.stdout.readline().strip() == '0'
        future = pool.submit(send, route, {})
        host = eventually(lambda: sql("""SELECT t.PROCESSLIST_HOST FROM performance_schema.data_locks l
            JOIN performance_schema.threads t ON t.THREAD_ID=l.THREAD_ID
            WHERE l.OBJECT_SCHEMA='shop' AND l.OBJECT_NAME='inventory' AND l.LOCK_STATUS='WAITING' LIMIT 1"""),
            seconds=8).split(':')[0]
        assert host in stores
        # 此实例唯一连接阻塞在库存更新。在同一入口找到一笔命中它的其他请求。
        for _ in range(6):
            status, hops, data, retry = send('orders/preview', {})
            assert len(hops) == 1
            if hops == [host]:
                assert status == 503 and retry == '2' and data.get('code') == 0, (status, retry)
                break
        else:
            raise AssertionError("未覆盖连接池耗尽")
        print('PASS 连接池耗尽返回 503 和 Retry-After，网关未重发 POST')
        multi = False
        for _ in range(9):
            status, hops, data, _ = send('cart')
            assert status == 200 and data['data']['count'] == 1
            if len(hops) == 2:
                assert hops[0] == host and hops[1] != host
                multi = True
                break
        assert multi, '没有观察到读请求在入口切换节点'
        docker('kill', stores[host])
        code, hops, _, _ = future.result(timeout=8)
        assert code == 502 and hops == [host], (code, len(hops))
        txn.stdin.write('ROLLBACK;\n')
        txn.stdin.flush()
    assert sql(snapshot) == '0\t0\t1'
    assert request('orders/proposals/' + proposal)['orderId'] is None
    order = request(route, {})['orderId']
    assert order and sql(snapshot) == '1\t1\t0'
    print('PASS 读请求自动切换。确认在途实例被强杀后收到 502，原单核对后再确认，仅预占 1 件')
    docker('start', stores[host])
    eventually(lambda: reachable(3), seconds=90, interval=1)
    assert request(route, {})['orderId'] == order and sql(snapshot) == '1\t1\t0'
    result = dict(replicas=3, pool_per_replica=1, overloaded_status=503, retry_after_s=2,
                  read_hops=2, interrupted_status=code, interrupted_post_hops=len(hops),
                  before_retry=[0, 0, 1], after_replay=[1, 1, 0], reachable_after_restart=3)
    print('PASS 重启后 3 个实例重新接流，同一确认单仍返回原订单')
    Path('.tools/ingress-report.json').write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    os.chdir(ROOT)
    if not JAR.is_file() or not __debug__:
        raise RuntimeError('请先构建服务并启用 Python 断言')
    Path('.tools').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        exercise(stack, Path(tmp))
