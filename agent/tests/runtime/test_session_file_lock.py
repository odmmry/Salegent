"""从独立进程探测 SQLite 文件锁，避免只在一个连接内验证应用层版本号。"""
import os
import sqlite3
import subprocess
import sys

import pytest

from app.session.store import ChatSessions


def other_writer(path):
    code = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=0)
try:
    db.execute('BEGIN IMMEDIATE')
except sqlite3.OperationalError as exc:
    print(exc.sqlite_errorcode)
else:
    print('acquired')
finally:
    db.close()
"""
    return subprocess.check_output([sys.executable, "-c", code, str(path)], text=True).strip()


@pytest.mark.skipif(os.name != "posix", reason="POSIX 进程级文件锁")
def test_another_connection_does_not_release_active_sqlite_lock(tmp_path):
    path = tmp_path / "chat" / "sessions.sqlite3"
    store = ChatSessions(path)
    with store.connection() as writer:
        assert path.stat().st_mode & 0o077 == 0
        writer.execute("BEGIN IMMEDIATE")
        assert other_writer(path) == str(sqlite3.SQLITE_BUSY)
        with ChatSessions(path).connection() as reader:
            assert reader.execute("SELECT COUNT(*) FROM chats").fetchone() == (0,)
        assert other_writer(path) == str(sqlite3.SQLITE_BUSY)
    assert other_writer(path) == "acquired"
