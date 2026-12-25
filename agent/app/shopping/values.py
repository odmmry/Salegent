"""统一读取目录数值和历史容量，缺失及格式不明的值不参与比较。"""
from decimal import Decimal
import re
import unicodedata

NUMERIC = {"INTEGER", "NUMBER", "CAPACITY"}


def storage_gb(label):
    """按厂商标称容量换算。组合盘、范围和无法解析的值都不能作为最低容量依据。"""
    value = unicodedata.normalize("NFKC", str(label)).upper()
    match = re.fullmatch(r"\s*(\d{1,6}(?:\.\d{1,3})?)\s*(GB|TB)\s*", value)
    if not match:
        return None
    size = Decimal(match[1]) * (1000 if match[2] == "TB" else 1)
    if size <= 0:
        return None
    return int(size) if size == int(size) else float(size)


def numeric(raw, kind):
    if kind == "CAPACITY":
        return storage_gb(raw)
    if not re.fullmatch(r"-?[0-9]{1,9}(?:[.][0-9]{1,6})?", str(raw)):
        return None
    value = Decimal(str(raw))
    if kind == "INTEGER" and (value <= 0 or value != int(value)):
        return None
    return int(value) if value == int(value) else float(value)
