"""在独立库上启动两个仅本机可达的临时只读实例。退出时只停止本次创建的实例。"""
from contextlib import contextmanager
import os
import subprocess
import sys
import time
from urllib.request import urlopen

from catalog_100k import ROOT, verify


@contextmanager
def instance(port, pool, metadata):
    with open(f".tools/search-{port}.log", "a") as log:
        worker = subprocess.Popen([sys.executable, "-c",
            f"from catalog_100k import serve; serve({port}, {pool}, {metadata})"],
            cwd=ROOT / "scripts/bench", stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(120):
                if worker.poll() is not None:
                    raise RuntimeError(f"检查端口或 .tools/search-{port}.log")
                try:
                    with urlopen(f"http://127.0.0.1:{port}/api/user/product/schema", timeout=5) as r:
                        if r.status == 200:
                            break
                except OSError:
                    time.sleep(.25)
            else:
                raise TimeoutError("等待测试实例超时")
            yield
        finally:
            worker.terminate()
            worker.wait(timeout=20)


if __name__ == "__main__":
    os.chdir(ROOT)
    experiment = sys.argv[1]
    port = {"pool": 18181, "metadata": 18182, "repeat": 18182, "verify": 18182}[experiment]
    with instance(18183, 4, False), instance(port, 8 if experiment == "pool" else 4, experiment != "pool"):
        if experiment == "verify":
            verify(18183, 18182)
            print("All pages identical with and without metadata cache.")
        else:
            subprocess.run(["node", "scripts/bench/compare_search.cjs", experiment], check=True)
