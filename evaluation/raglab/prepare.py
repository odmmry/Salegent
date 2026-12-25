"""只在显式执行时下载离线对照用的 ONNX 模型，与应用权重分开存放。"""
from pathlib import Path
import hashlib
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CACHE = ROOT / ".tools/raglab/Xenova"
PINS = {
    "bge-base-zh-v1.5": ("71e50dc531959f9e04ebf190ea25b00261a0a186", "7dfbf1966ebf99d471c3796e9b457329d2b2182b817e144f1e904b957745c839", "b665f3bba56c3119bc76ba131ebcc544d720a7408cb11581bdf354aaa0198d43"),
    "bge-large-zh-v1.5": ("a48549b3259a6165364f226599cd91f39923d5d5", "7dfbf1966ebf99d471c3796e9b457329d2b2182b817e144f1e904b957745c839", "49277b15e898b5cd50f87f13f677609a9cdde71d24fa8817477ca50076bf13ef"),
    "bge-reranker-base": ("280bcc27a84e0b898c251e06fddb25171bd9b101", "48564c5c7d3fa64d85d95e65414a542385f88b0f128fd8d4163fd7a57f2be05c", "dd98f3e67837d23210a6b7550c08cced4f61845b940ac45be3565840a10f3244"),
}


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def verify(download=False):
    for name, (commit, tokenizer, weights) in PINS.items():
        for asset, expected in (("tokenizer.json", tokenizer), ("onnx/model_quantized.onnx", weights)):
            dest = CACHE / name / Path(asset).name
            if dest.is_file() and digest(dest) == expected:
                continue
            if not download:
                raise ValueError(f"请先运行 evaluation/raglab/prepare.py 校验并准备 {dest}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            url = f"https://huggingface.co/Xenova/{name}/resolve/{commit}/{asset}"
            with tempfile.TemporaryDirectory(dir=dest.parent) as work:
                tmp = Path(work) / dest.name
                subprocess.run(["curl", "-fsSL", "--retry", "2", "--max-time", "300", url, "-o", str(tmp)], check=True)
                if digest(tmp) != expected:
                    raise ValueError(f"文件校验失败 {name}/{asset}")
                tmp.replace(dest)


if __name__ == "__main__":
    verify(download=True)
