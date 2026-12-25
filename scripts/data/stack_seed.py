"""生成隔离演示库的初始化脚本。密钥保留在本地且不进入构建上下文。"""
import contextlib
from pathlib import Path
import secrets
import seed_catalog
from seed_employees import seed

folder = Path(".tools/stack")
folder.mkdir(mode=0o700, parents=True, exist_ok=True)
env = folder / "local.env"
if not env.exists():
    with env.open("x") as out:
        env.chmod(0o600)
        for name in "DB_ROOT STORE_DB TRACK_DB JWT_SECRET BANK_SECRET TRACK_SECRET BROKER_SECRET REDIS_SECRET ADMIN_INITIAL".split():
            print(name + "=" + secrets.token_hex(32 if name != "ADMIN_INITIAL" else 8), file=out)
config = dict(line.split("=",1) for line in env.read_text().splitlines())
with (folder / "seed.sql").open("w") as out, contextlib.redirect_stdout(out):
    print("SET NAMES utf8mb4; CREATE DATABASE salegent; USE salegent;")
    for sql in sorted(Path("backend/sql").glob("*.sql")):
        print(sql.read_text())
        if sql.name == "001_catalog.sql":
            seed_catalog.main()
    print(seed("admin",config["ADMIN_INITIAL"]))
    print(f"CREATE USER 'store_app'@'%' IDENTIFIED BY '{config['STORE_DB']}';")
    print("GRANT SELECT,INSERT,UPDATE,DELETE ON salegent.* TO 'store_app'@'%';")
    print("CREATE DATABASE salegent_tracking; USE salegent_tracking;")
    print(Path("backend/salegent-tracking/schema.sql").read_text())
    print(f"CREATE USER 'tracking_app'@'%' IDENTIFIED BY '{config['TRACK_DB']}';")
    print("GRANT SELECT,INSERT,UPDATE ON salegent_tracking.* TO 'tracking_app'@'%';")
