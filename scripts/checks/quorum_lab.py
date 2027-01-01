"""仅管理本次创建的 3 个 RabbitMQ 容器。端口只映射至本机，节点独享网络。"""
import json
import os
import secrets
import socket
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from time import monotonic, sleep


def docker(*args, env=None, timeout=40):
    return subprocess.check_output(['docker', *args], text=True, timeout=timeout, env=env).strip()


def eventually(test, seconds=45, interval=.35):
    end = monotonic() + seconds
    while monotonic() < end:
        try:
            result = test()
            if result:
                return result
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        sleep(interval)
    raise TimeoutError("集群未达到预期状态")


class Brokers:
    def __init__(self):
        self.group = 'salegent-quorum-' + secrets.token_hex(7)
        self.nodes = ('mq1', 'mq2', 'mq3')
        self.password = secrets.token_hex(24)
        self.ids = {}
        self.ports = {}

    def ctl(self, node, *args):
        return docker('exec', '-u', 'rabbitmq', self.ids[node], 'rabbitmqctl', '-q', *args, timeout=25)

    def queues(self, node):
        result = self.ctl(node, 'list_queues', '--formatter=json', 'name', 'type', 'leader',
                          'members', 'online', 'messages', 'consumers')
        return {q['name'].rsplit('.', 1)[-1]: q for q in json.loads(result)}

    def kill(self, node):
        docker('kill', self.ids[node])

    def restart(self, node):
        docker('start', self.ids[node])

    def start(self, stack):
        docker('network', 'create', self.group)
        stack.callback(docker, 'network', 'rm', self.group)
        env = dict(os.environ, LAB_COOKIE=secrets.token_hex(24), RABBITMQ_DEFAULT_PASS=self.password)
        for node in self.nodes:
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            self.ports[node] = port
            cid = docker('run', '--pull=never', '-d', '--hostname', node,
                         '--name', self.group + '-' + node, '--network', self.group, '--network-alias', node,
                         '-p', f'127.0.0.1:{port}:5672', '--memory=512m',
                         '-e', 'RABBITMQ_DEFAULT_PASS', '-e', 'RABBITMQ_DEFAULT_USER=salegent',
                         '-e', 'LAB_COOKIE', '-e', 'RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS=+S 2:2',
                         'rabbitmq:4.2-alpine', 'sh', '-ec',
                         'umask 077; printf %s "$LAB_COOKIE" > /var/lib/rabbitmq/.erlang.cookie; '
                         'unset LAB_COOKIE; exec docker-entrypoint.sh rabbitmq-server', env=env)
            self.ids[node] = cid
            stack.callback(docker, 'rm', '-fv', cid)
        for node in self.nodes:
            docker('exec', '-u', 'rabbitmq', self.ids[node], 'sh', '-c',
                   'until nc -z 127.0.0.1 5672; do sleep 1; done', timeout=40)
            if node != 'mq1':
                self.ctl(node, 'join_cluster', 'rabbit@mq1')
        expected = {'rabbit@' + n for n in self.nodes}
        def ready():
            state = json.loads(self.ctl('mq1', 'cluster_status', '--formatter=json'))
            return set(state['running_nodes']) == expected
        eventually(ready)
        print('PASS 三个 RabbitMQ 节点均已加入独立测试集群', file=sys.stderr, flush=True)


@contextmanager
def cluster():
    with ExitStack() as stack:
        lab = Brokers()
        lab.start(stack)
        yield lab
