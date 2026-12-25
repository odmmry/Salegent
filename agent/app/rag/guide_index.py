"""载入并验证本地核对过的厂商资料。来源与适用范围只从资料清单获取。"""
from datetime import date
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "samples/software-guides-v1"
SOURCES = {
    "Unreal Engine": "dev.epicgames.com",
    "Unity": "docs.unity3d.com",
    "SOLIDWORKS": "www.solidworks.com",
    "Inventor": "help.autodesk.com",
    "Revit": "www.autodesk.com",
    "MATLAB": "www.mathworks.com",
}


def build_index(guides):
    docs = {}
    for guide in guides:
        product = guide["product"]
        url = urlsplit(guide["url"])
        platform = guide.get("platform", "all")
        if product not in SOURCES or url.scheme != "https" or url.netloc != SOURCES[product]:
            raise ValueError(f"{product} 来源与厂商不符")
        if platform not in {"all", "windows", "mac", "linux"} or not guide["release"].strip():
            raise ValueError(f"{product} 缺少有效平台或版本")
        date.fromisoformat(guide["reviewed"])
        keys = set()
        for key, heading, text in guide["sections"]:
            if key in docs or not re.fullmatch("[a-z0-9_]+", key):
                raise ValueError(f"段落编号冲突或格式错误 {key}")
            if not heading.strip() or not text.strip():
                raise ValueError(f"{key} 缺少标题或正文")
            keys.add(key)
            docs[key] = dict(product=product, release=guide["release"], title=guide["title"],
                             url=guide["url"], reviewed=guide["reviewed"], heading=heading, text=text)
        if not keys or not set(guide.get("native_filter", {}).get("sources", [])) <= keys:
            raise ValueError(f"{product} 选购条件引用了其他版本或不存在的段落")
    return docs


GUIDES = [g for filename in ("guides.json", "engines.json")
          for g in json.loads((DATA/filename).read_text(encoding="utf-8"))]
DOCS = build_index(GUIDES)
PLATFORMS = {key: g.get("platform", "all") for g in GUIDES for key, _, _ in g["sections"]}
