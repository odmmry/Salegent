"""只为开发和临时测试库生成员工初始数据。密码摘要与 Spring Security 5.8 PBKDF2 格式一致。"""
import hashlib
import secrets
from pathlib import Path


def seed(username, password):
    assert username in ('admin', 'operator', 'warehouse', 'support')
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 310000)
    encoded = (salt + digest).hex()
    return (f"INSERT INTO employee(username,password_hash,role) VALUES('{username}','{encoded}',"
            f"'{username.upper()}') ON DUPLICATE KEY UPDATE username=username;")


if __name__ == '__main__':
    for name in ('admin', 'operator', 'warehouse', 'support'):
        file = Path('.tools/db/employee-' + name)
        if not file.exists():
            with file.open('x') as out:
                file.chmod(0o600)
                out.write(secrets.token_hex(16))
        print(seed(name, file.read_text().strip()))
