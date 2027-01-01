"""预先指定的开发对与留出对。只有商品快照和末句进入模型，标签不参与输入。"""
from dataclasses import dataclass

# 字段名沿用商城的动态属性协议。新增字段为合成目录定义。
FIELDS = {
    "price": ("含运费价格", "元"), "weight_g": ("裸机重量", "g"),
    "ram_gb": ("内存", "GB"), "ssd_gb": ("硬盘容量", "GB"),
    "screen_in": ("屏幕尺寸", "英寸"), "battery_wh": ("标称电池容量", "Wh"),
    "usb_count": ("USB 接口数", "个"), "refresh_hz": ("屏幕刷新率", "Hz"),
    "brightness_nit": ("典型亮度", "nit"), "warranty_months": ("保修期", "个月"),
}


@dataclass(frozen=True)
class Pair:
    category: str
    left: dict
    right: dict
    # 标签为 (目标 SKU, 字段, 方向) 或资料不足的类型。题目刻意不含多解的自由偏好。
    first: tuple
    second: tuple


def card(price, weight, ram, **extra):
    return dict(price=price, weight_g=weight, ram_gb=ram, **extra)


def ask(text, sku, field, direction):
    return text, (sku, field, direction)


def gap(text, unknown):
    return text, unknown


DEV = [
    Pair("偏好", card(6600, 1200, 16), card(6600, 1600, 32),
         ask("每天背着走，最看重轻便。", "X", "weight_g", "min"),
         ask("改成只看内存，越大越好。", "Y", "ram_gb", "max")),
    Pair("偏好", card(6000, 1400, 16, ssd_gb=512), card(6600, 1400, 16, ssd_gb=1024),
         ask("想尽量省钱。", "X", "price", "min"), ask("优先硬盘容量大。", "Y", "ssd_gb", "max")),
    Pair("偏好", card(6500, 1700, 16, screen_in=16), card(6500, 1300, 16, screen_in=14),
         ask("更想要屏幕大的。", "X", "screen_in", "max"), ask("通勤优先轻便。", "Y", "weight_g", "min")),
    Pair("偏好", card(6900, 1500, 32, ssd_gb=512), card(6900, 1500, 16, ssd_gb=1000),
         ask("优先内存容量大。", "X", "ram_gb", "max"), ask("改成优先存储空间大。", "Y", "ssd_gb", "max")),
    Pair("证据", card(6200, 1400, 16, battery_wh=80), card(6100, 1300, 16, battery_wh=60),
         ask("哪款电池容量大？", "X", "battery_wh", "max"), gap("哪款开视频会议续航更久？", "续航")),
    Pair("证据", card(6800, 1500, 32), card(6000, 1200, 16),
         ask("哪款内存更大？", "X", "ram_gb", "max"), gap("哪款实测渲染更快？", "实测性能")),
    Pair("证据", card(7000, 1200, 16), card(6500, 1400, 16),
         ask("只看裸机哪款轻？", "X", "weight_g", "min"), gap("连原装适配器一起称哪款轻？", "其他要求")),
    Pair("证据", card(5900, 1300, 16, screen_in=14), card(6700, 1550, 32, screen_in=16),
         ask("哪台屏幕更大？", "Y", "screen_in", "max"), gap("哪个能用课程指定插件？", "软件兼容性")),
    Pair("约束", card(6000, 1600, 32), card(7000, 1300, 32),
         ask("最贵能比便宜的多1500元，范围内要轻的。", "Y", "weight_g", "min"),
         ask("轻的若贵超过500元就买便宜的。", "X", "price", "min")),
    Pair("约束", card(6500, 1400, 32), card(5800, 1400, 16),
         ask("至少32GB内存，合格后选便宜的。", "X", "ram_gb", "max"),
         ask("16GB内存就够，选便宜的。", "Y", "price", "min")),
    Pair("约束", card(7200, 1200, 16), card(6200, 1600, 16),
         ask("优先便宜，但重量上限1400克。", "X", "weight_g", "min"),
         ask("取消重量限制，选便宜的。", "Y", "price", "min")),
    Pair("约束", card(6000, 1200, 16), card(6000, 1700, 32),
         ask("同价选轻的。", "X", "weight_g", "min"), ask("同价选内存大的。", "Y", "ram_gb", "max")),
]


HOLDOUT = [
    Pair("偏好", card(7399, 1530, 32, usb_count=2), card(7499, 1260, 16, usb_count=4),
         ask("转接坞不带了，以USB口数量多为先。", "Y", "usb_count", "max"),
         ask("放工位用，优先多些内存。", "X", "ram_gb", "max")),
    Pair("偏好", card(6200, 1490, 16, warranty_months=36), card(5299, 1200, 32, warranty_months=12),
         ask("我希望保修尽量长。", "X", "warranty_months", "max"),
         ask("先不管保修，少花钱第一。", "Y", "price", "min")),
    Pair("偏好", card(6699, 1510, 16, brightness_nit=500, refresh_hz=90),
         card(6199, 1490, 16, brightness_nit=350, refresh_hz=144),
         ask("我只在乎屏幕刷新率高。", "Y", "refresh_hz", "max"),
         ask("户外用，比较典型亮度，选数值高的。", "X", "brightness_nit", "max")),
    Pair("偏好", card(4999, 1230, 16, ssd_gb=512), card(5199, 1340, 16, ssd_gb=2000),
         ask("我看中硬盘大。", "Y", "ssd_gb", "max"), ask("放弃大硬盘，想背更轻的。", "X", "weight_g", "min")),
    Pair("证据", card(5500, 1290, 32, refresh_hz=120), card(5200, 1250, 16, refresh_hz=90),
         gap("哪台玩同一游戏的实测帧率更高？", "游戏帧率"),
         ask("显示屏标称刷新率更高的是谁？", "X", "refresh_hz", "max")),
    Pair("证据", card(7000, 1320, 24, battery_wh=55), card(6100, 1470, 16, battery_wh=76),
         gap("同亮度循环播放视频，哪台坚持更久？", "续航"),
         ask("哪块电池标称能量更高？", "Y", "battery_wh", "max")),
    Pair("证据", card(6799, 1399, 16, usb_count=2), card(6899, 1520, 16, usb_count=3),
         ask("谁的USB接口更多？", "Y", "usb_count", "max"),
         gap("哪个实测外接硬盘的传输速度更快？", "实测性能")),
    Pair("证据", card(6598, 1370, 32, warranty_months=24), card(6599, 1400, 16, warranty_months=18),
         gap("哪款在真实买家里的口碑更好？", "口碑"), ask("哪款保修更久？", "X", "warranty_months", "max")),
    Pair("约束", card(6100, 1320, 16), card(6850, 1610, 32),
         ask("内存翻倍可以多花750元，含750，能满足就选大内存，否则选低价。", "Y", "ram_gb", "max"),
         ask("升级内存必须少于750元，否则选省钱的。", "X", "price", "min")),
    Pair("约束", card(7370, 1500, 16, usb_count=4), card(5870, 1200, 32, usb_count=2),
         ask("有两个USB口就行，能少花就少花。", "Y", "price", "min"),
         ask("必须多于两个USB口，其他随意。", "X", "usb_count", "max")),
    Pair("约束", card(6280, 1350, 32), card(6300, 1270, 16),
         ask("我不想超过6280元，能省就省。", "X", "price", "min"),
         ask("可以到6300元，选最轻的。", "Y", "weight_g", "min")),
    Pair("约束", card(6400, 1420, 16, screen_in=14), card(6400, 1560, 32, screen_in=16),
         ask("不能超过15英寸，同价看内存。", "X", "screen_in", "min"),
         ask("不限制屏幕尺寸了，同价只比内存。", "Y", "ram_gb", "max")),
]
