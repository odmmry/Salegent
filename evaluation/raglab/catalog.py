"""离线商品规格压力集。输入使用页面已知的产品及平台，不以答案反推线上检索范围。"""
from dataclasses import dataclass
import json
from random import Random
from urllib.parse import urlsplit

from prepare import HERE

LABELS = {
    "cpu":"处理器 CPU", "ram":"运行内存 RAM", "graphics":"显卡 GPU", "storage":"存储空间 硬盘",
    "os":"操作系统", "dx":"DirectX", "network":"网络", "sound":"声卡", "vr":"VR 设备",
    "architecture":"架构", "battery":"电池能量", "weight":"整机重量", "display":"屏幕规格", "resolution":"分辨率与像素密度",
    "bandwidth":"内存带宽", "gpu":"图形处理器", "bluetooth":"蓝牙版本", "wifi":"无线网络规格",
    "width":"宽度", "depth":"深度","height":"高度","temperature":"工作温度",
    "windows":"Windows 系统版本", "mac":"macOS 系统版本", "linux":"Linux 发行版与环境",
    "remote":"远程开发存储", "ssh":"OpenSSH 版本", "docker":"Docker 版本", "wsl":"WSL 版本"
}
ASK = {
    "cpu": ("CPU 怎么选","处理器有啥要求","中央处理器怎么看"),
    "ram": ("运行内存","内存条容量","运存要几个 G"),
    "graphics": ("显卡要哪档","GPU 选型","图形卡写了哪些"),
    "storage": ("硬盘空间","得给它留多少盘","占多大存储"),
    "os": ("操作系统版本","系统要多新","能用哪一代系统"),
    "dx": ("DirectX 版本","要装哪版 DX","DX 要几代"),
    "network": ("网络条件","宽带要求","对网络有什么要求"),
    "battery": ("电池多少瓦时","电池容量","电池能量"),
    "weight": ("裸机有多重","整机重量","带出门几公斤"),
    "display": ("屏幕规格","显示屏要求","屏幕参数"),
    "resolution": ("原生分辨率","每英寸像素数","屏幕像素密度"),
    "bluetooth": ("蓝牙第几代","蓝牙版本","蓝牙协议版本"),
    "wifi": ("无线网卡规格","WiFi 标准","无线网络制式"),
    "gpu": ("图形处理器核心数","GPU 有几核","显卡核心数量"),
    "bandwidth": ("内存带宽","内存吞吐量","内存每秒传几个 GB"),
    "windows": ("Windows 版本","微软系统要求","Win 版本"),
    "linux": ("Linux 发行版","Ubuntu 系统要求","支持哪些 Linux 桌面"),
    "mac": ("macOS 版本","苹果系统要求","Mac 系统版本"),
    "remote": ("远程开发能挂 NFS 吗","远程开发盘能用 SMB 吗","远程机器的存储选择"),
    "ssh": ("远端 OpenSSH 门槛","SSH 服务端版本","远程开发的 SSH 要多新"),
    "docker": ("容器引擎版本","Docker 版本","容器跑 IDE 的 Docker 要求"),
}
LEVEL = {"minimum":"最低","recommended":"推荐","both":"最低及推荐"}
PLATFORM = {"windows":"Windows","mac":"macOS","linux":"Linux"}
HOSTS = {"game":"store.steampowered.com","software":"store.steampowered.com",
         "ide":"www.jetbrains.com","hardware":"support.apple.com"}


@dataclass
class Case:
    id: str
    question: str
    gold: list[str]
    pool: list[str]
    group: str


def sources():
    return [json.loads(line) for line in (HERE/"sources.jsonl").read_text().splitlines()]


def catalog(records=None):
    texts, topics, cases = {}, {}, []
    for src in (sources() if records is None else records):
        uid, product, family = src["id"], src["product"], src["family"]
        url = urlsplit(src["url"])
        if url.scheme != "https" or url.netloc != HOSTS[family]:
            raise ValueError(uid)
        # 固定种子按产品采样，先定页面范围，再从页面字段产生可复核的合成问法。
        rng = Random(uid)
        groups = {}
        for field, value in src["specs"].items():
            path = field.split(".")
            platform, tier, tag = path if len(path)==3 else ("all","",field)
            key = uid+"."+field
            if not value.strip() or key in texts:
                raise ValueError(key)
            texts[key] = " ".join([product, PLATFORM.get(platform,""), LEVEL.get(tier,""), LABELS[tag],value])
            topics[key] = frozenset([{"mac":"os","linux":"os","windows":"os","gpu":"graphics"}.get(tag,tag)])
            groups.setdefault(platform, []).append(key)
        for j in range(4):
            platforms = [p for p,ids in groups.items() if sum(k.split(".")[-1] in ASK for k in ids)>=3]
            if not platforms:
                raise ValueError(uid)
            platform = platforms[j % len(platforms)]
            pool = groups[platform]
            options = [k for k in pool if k.split(".")[-1] in ASK]
            for attempt in range(60):
                target = rng.sample(options, 1 if j<2 else 2)
                if len({k.split(".")[-1] for k in target}) != len(target):
                    continue
                if j == 0 or not any(set(c.gold)==set(target) for c in cases[-j:]):
                    break
            else:
                raise ValueError((uid,j))
            parts = []
            for k in target:
                tier, tag = k.split(".")[-2:]
                prefix = rng.choice(["最低","推荐"]) if tier=="both" else LEVEL.get(tier,"")
                parts.append(prefix+rng.choice(ASK[tag]))
            q = product+" "+PLATFORM.get(platform,"")+"，"+"，另外".join(parts)+"？"
            cases.append(Case(f"{uid}-{j}",q,target,pool,family))
    return texts, topics, cases
