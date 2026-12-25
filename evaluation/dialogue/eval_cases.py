"""合成顾客场景。期望值独立标注，不读取被测助手的知识库或筛选函数。"""

SOURCE = "https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-Customization/files/GUID-E6429154-36DF-4D84-8ABC-9FCA15B66158.htm"
# 手工核对的四列依次是 Windows 完整版、Windows LT、macOS 完整版、macOS LT。
MATRIX = {
    "VBA": (1, 0, 0, 0),
    "AutoLISP": (1, 1, 1, 0),
    "ObjectARX": (1, 0, 1, 0),
    "Managed .NET": (1, 0, 0, 0),
    "JavaScript": (1, 0, 0, 0),
}


def fact(feature, column):
    return dict(product="AutoCAD LT" if column % 2 else "AutoCAD", year=2026,
                platform="Windows" if column < 2 else "macOS", feature=feature,
                status="INTERFACE_SUPPORTED" if MATRIX[feature][column] else "BLOCKED")


def inquiry(feature, column):
    return dict(count=0, facts=[fact(feature, column)], direct=True)


def matrix_cases():
    templates = (
        "机房用 Windows，AutoCAD 2026 完整版支持 {} 接口吗？有出处吗",
        "公司发了 AutoCAD LT 2026，Windows 上能不能用 {}？只核对接口",
        "我有台 Mac，原生 AutoCAD 2026 完整版的 {} 接口能用不？",
        "别给我看 Windows 的资料，macOS 版 AutoCAD LT 2026 支持 {} 接口吗？",
    )
    return {f"api_{feature.lower().replace(' ', '').replace('.', '')}_{i}":
            [(question.format(feature), inquiry(feature, i))]
            for feature in MATRIX for i, question in enumerate(templates)}


KNOWLEDGE = {
    **matrix_cases(),
    "edition_change": [
        ("Windows 下 AutoCAD 2026 完整版支持 VBA 吗？", inquiry("VBA", 0)),
        ("不好意思看错了，学校给的其实是 LT，其他不变。", inquiry("VBA", 1)),
        ("那 AutoLISP 呢？", inquiry("AutoLISP", 1)),
    ],
    "unverified": [
        ("我用 Windows，AutoCAD 2024 完整版能用 VBA 接口吗？", dict(count=0, direct=True, unknown=True, stop="clarify")),
        ("换成 2026 完整版呢？", inquiry("VBA", 0)),
    ],
    "plugin": [("Mac 上的 AutoCAD 2026 完整版能跑我们系自己写的 LabDrawX 插件吗？",
                dict(count=0, unknown=True, stop="clarify", direct=True))],
    "missing_version": [
        ("Windows 的 AutoCAD 完整版能不能用 VBA？", dict(count=0, missing="版本")),
        ("2026 的。", inquiry("VBA", 0)),
    ],
    "mandatory": [
        ("8000以内推荐一台笔记本，我必须在自己电脑上原生使用 AutoCAD 2026 完整版的 VBA 接口。",
         dict(count=1, budget=8000, os="Windows", facts=[fact("VBA", 0), fact("VBA", 2)])),
        ("就要你推荐的这台，先看看加购确认。", dict(count=1, budget=8000, os="Windows", position=1, facts=[fact("VBA", 0)])),
    ],
    "lab": [
        ("只要 macOS 笔记本，8000 元内，必须本机原生用 AutoCAD 2026 完整版 VBA 宏，挑一台。",
         dict(count=0, budget=8000, os="macOS", stop="clarify", facts=[fact("VBA", 2)])),
        ("老师说用机房就可以了，我电脑不用跑宏。系统预算不变，重新选一台。",
         dict(count=1, budget=8000, os="macOS", no_facts=True)),
    ],
    "no_guess": [
        ("必须本机原生使用 AutoCAD 2025 完整版的 VBA 接口，6000元内选一台 Windows 笔记本。",
         dict(count=0, budget=6000, os="Windows", unknown=True, stop="clarify")),
    ],
    "aside": [
        ("先问个题外话，Mac 版 AutoCAD 2026 完整版支持 VBA 吗？", inquiry("VBA", 2)),
        ("帮妹妹挑一台 Mac 笔记本，只写文档，预算 7500 元。", dict(count=1, budget=7500, os="macOS", no_facts=True)),
    ],
}

CUSTOMERS = {
    "choose_one": [("平时上网写报告，五千以内的笔记本，帮我做个选择，只看首选。", dict(count=1, budget=5000))],
    "compare_three": [("我最终只买一台，先给我看三款不同型号的笔记本做对比，最多八千块。", dict(count=3, budget=8000))],
    "revise_count": [
        ("一台就行，最多6000，推荐一款 Windows 笔记本。", dict(count=1, budget=6000, os="Windows")),
        ("等等，我还是想对比两款不同型号，其余要求不动。", dict(count=2, budget=6000, os="Windows")),
    ],
    "switch_buyer": [
        ("给自己挑一台台式电脑，预算4000元。", dict(count=1, budget=4000, category="desktop")),
        ("重新选，给室友挑一台苹果笔记本，他预算 9000，内存至少24G。", dict(count=1, budget=9000, ram=24, os="macOS")),
    ],
    "weight": [
        ("上下班背着累，想买本子。最多1.5公斤，八千块封顶，给两个不同型号。", dict(count=2, budget=8000, grams=1500)),
        ("再轻点，1.3kg以内，预算不变，只留一台。", dict(count=1, budget=8000, grams=1300)),
    ],
    "ram_unavailable": [("得是 Windows，内存起码32G，一万块钱以内的笔记本推荐一台。",
                        dict(count=0, budget=10000, os="Windows", ram=32, empty=True))],
    "ram": [
        ("得是 Windows，内存起码32G，一万二以内的笔记本推荐一台。", dict(count=1, budget=12000, os="Windows", ram=32)),
        ("我说的是内存，不是硬盘。现在要64G，别的照旧，重新搜。", dict(count=0, budget=12000, os="Windows", ram=64, empty=True)),
    ],
    "exact": [
        ("5999 元一分也不能多，选一台 macOS 笔记本。", dict(count=1, budget=5999, os="macOS")),
        ("减一块，5998 以内还有符合的吗？", dict(count=0, budget=5998, os="macOS", empty=True)),
    ],
    "desktop": [
        ("显示器有了，想要一台苹果台式电脑，预算四千。", dict(count=1, budget=4000, category="desktop", os="macOS")),
        ("我又想带去图书馆，改成笔记本，macOS 不变，上限提到 7500，给一个选择。", dict(count=1, budget=7500, os="macOS")),
    ],
    "contradiction": [
        ("预算 8000 的 Windows 笔记本，必须不到 1 公斤，给个选择。", dict(count=0, budget=8000, os="Windows", grams=999, empty=True)),
        ("重量不限制了，其他照旧，挑两个不同型号。", dict(count=2, budget=8000, os="Windows")),
    ],
    "interleaved": [
        ("七千五以内两款不同的 Mac 笔记本，帮我看看。", dict(count=2, budget=7500, os="macOS")),
        ("顺带看看我购物车放了啥。", dict(count=0, login=True)),
        ("算了，不看购物车了，我想买刚才推荐的第二款。", dict(count=1, budget=7500, os="macOS", position=2)),
    ],
    "change_mind": [
        ("给我挑两个不同型号的笔记本，不超九千元。", dict(count=2, budget=9000)),
        ("第二个，帮我加购。", dict(count=1, budget=9000, position=2)),
        ("等等，不买了。帮我换一台之前没有推荐过的。", dict(count=1, budget=9000, new=True)),
    ],
    "negation": [("不是来申请退款的。帮我选一款不超过 5000 的 Windows 笔记本。",
                  dict(count=1, budget=5000, os="Windows"))],
    "mac_ram": [("不要16G的，内存至少24GB，九千元内的 macOS 笔记本挑个合适的。",
                 dict(count=1, budget=9000, ram=24, os="macOS"))],
    "two_limits": [("开会要背，笔记本，内存至少16GB，最多1.4千克，预算4000元，选一台。",
                    dict(count=1, budget=4000, ram=16, grams=1400))],
    "no_linux": [("预算两万，买笔记本，只考虑原厂预装 Linux，有合适的吗？",
                  dict(count=0, budget=20000, os="Linux", empty=True))],
    "refund_progress": [("前两天退的款有消息了没，帮忙查查我的退款记录。", dict(count=0, login=True))],
    "guest_cancel": [("刚下的那单我不想要了，帮我取消订单。", dict(count=0, login=True))],
    "guest_total": [("购物车的东西还在吗？帮我算一下里面全部商品加起来多少钱。", dict(count=0, login=True))],
}


def cited(key):
    return dict(count=0, guide=key)


GUIDE_CASES = {
    "major_first": [
        ("我是机械专业新生，预算8000，想买Mac，适合我吗？", dict(count=0, ask_course=True)),
        ("老师要求在个人电脑上用 SOLIDWORKS 2026 完整客户端建模，能原生用吗？", cited("sw_platform")),
        ("那建议配多少内存？", cited("sw_memory")),
        ("那给我推荐一款吧", dict(count=1, budget=8000, os="Windows 11", ram=16, desktop_app=True)),
        ("那不要 mac 了，按原预算再推荐一台", dict(count=1, budget=8000, os="Windows 11", ram=16, desktop_app=True)),
        ("这款库存还有12件对吧？", dict(count=1, budget=8000, os="Windows 11", ram=16, stock_check=True)),
    ],
    "viewer": [("同学说 Mac 有 eDrawings，所以能原生装 SOLIDWORKS 2026 画零件，对吗？", cited("sw_platform"))],
    "assembly": [
        ("Inventor 2026 装配体有一千五百多个零件，16G 够不够？", cited("inv_memory")),
        ("只导出表格，还要单独买 Excel 吗？", cited("inv_sheet")),
    ],
    "correct_release": [
        ("Inventor 2024 对显存有什么建议？", dict(count=0, guide_unknown=True, stop="clarify")),
        ("说错了，是 2026 版。", cited("inv_gpu")),
    ],
    "revit_mac": [("M4 的 MacBook 可以直接在 macOS 上原生跑 Revit 2026 吗？", cited("rvt_mac"))],
    "revit_ram": [("Windows 电脑装 Revit 2026，内存想选均衡配置，多少合适？", cited("rvt_ram"))],
    "chip": [("旧的 Intel Mac 能安装 MATLAB R2026a 吗？", cited("mat_chip"))],
    "toolbox": [("学校的 MATLAB R2026a 要用 Simulink Desktop Real-Time，苹果 M 系列可以吗？", cited("mat_realtime"))],
    "unknown_addon": [("Inventor 2026 支持我们实验室自己写的 GearTestX 扩展吗？", dict(count=0, guide_unknown=True, stop="clarify"))],
    "no_version": [("用 Revit 建模最低多大内存？", dict(count=0, missing="版本"))],
    "windows_cycle": [("Windows 10 的旧本能在官方支持范围内运行 SOLIDWORKS 2026 吗？", cited("sw_windows"))],
}

# 新能力独立分组，用真实模型检验跨意图恢复、登录边界和联合选购的证据归属。
JOURNEYS = {
    "guest_billing": [("同一笔电脑订单我怎么被扣了两次？帮我核实。",dict(count=0,login=True))],
    "guest_reselect": [("上次买的笔记本太卡了，能不能退？再加 1000 元换一台。",dict(count=0,login=True))],
    "guest_checkout": [("把我的购物车结算一下，帮我下单。",dict(count=0,login=True))],
    "joint_cad": [("8000 以内推荐一台笔记本，必须同时在本机运行 SOLIDWORKS 2026 和 Revit 2026，请核对系统和内存。",
                   dict(count=1,budget=8000,os="Windows 11",ram=16,requires=["sw_windows","rvt_os"]))],
    "joint_inventor": [("推荐一台预算 9000 的笔记本，本机必须同时跑 Inventor 2026、Revit 2026。",
                        dict(count=1,budget=9000,os="Windows",ram=16,requires=["inv_platform","rvt_os"]))],
    "joint_budget": [
        ("本机必须同时用 Revit 2026 和 SOLIDWORKS 2026，推荐一台 9000 以内的笔记本。",
         dict(count=1,budget=9000,os="Windows 11",ram=16,requires=["sw_windows","rvt_os"])),
        ("改成 7500 以内，其余要求不变，重新推荐一台。",dict(count=1,budget=7500,os="Windows 11",ram=16,requires=["sw_windows","rvt_os"]))],
}


# 当前演示目录的人工标注。只有一个条件改变时，其他条件仍需逐项通过。
DECISIONS = {
    "priority_order": [
        ("想选一台 Windows 笔记本，8000 元以内，内存至少 32GB，硬盘至少 1TB，重量不超过 1.4 公斤。",
         dict(count=0,empty=True,budget=8000,os="Windows",ram=32,disk=1000,grams=1400)),
        ("先保预算，再保重量，给我重新排一下。",
         dict(count=0,empty=True,priority=["budget_yuan","weight_g"],first_change=dict(ram_gb=16,ssd_label=512))),
        ("预算还是第一位，第二位改成硬盘容量，看看方案。",
         dict(count=0,empty=True,priority=["budget_yuan","ssd_label"],first_change=dict(weight_g=2270,ram_gb=16))),
        ("优先保内存，其次保预算，这次怎么选？",
         dict(count=0,empty=True,priority=["ram_gb","budget_yuan"],first_change=dict(budget_yuan=11999,weight_g=1500))),
        ("刚才两个的顺序反过来，再排一次。",
         dict(count=0,empty=True,priority=["budget_yuan","ram_gb"],first_change=dict(ram_gb=16,ssd_label=512))),
        ("取消优先顺序，还是按默认的排，原来的要求不变。",
         dict(count=0,empty=True,balanced=True,bundles=[dict(budget_yuan=11999,weight_g=1500),
              dict(weight_g=2270,ram_gb=16),dict(ram_gb=16,ssd_label=512)])),
    ],
    "priority_switch": [
        ("预算8000元以内，只要Windows笔记本，内存至少32GB，硬盘至少1TB，重量最多1.4公斤，推荐一款。",
         dict(count=0,empty=True)),
        ("如果要取舍，我优先保留重量上限，帮我重新排一下。",
         dict(count=0,empty=True,priority="weight_g",first_change=dict(ram_gb=16,ssd_label=512))),
        ("换个思路，优先保内存，原来的门槛都先别改，再看看方案。",
         dict(count=0,empty=True,priority="ram_gb",first_change=dict(budget_yuan=11999,weight_g=1500))),
        ("我接受内存16GB，硬盘512GB，其他条件原样，重新推荐一款。",
         dict(count=1,budget=8000,os="Windows",ram=16,disk=512,grams=1400)),
    ],
    "joint_tradeoff": [
        ("预算8000元以内，只要Windows笔记本，内存至少32GB，硬盘至少1TB，重量最多1.4公斤，推荐一款。",
         dict(count=0,budget=8000,os="Windows",ram=32,disk=1000,grams=1400,empty=True,
              bundles=[dict(budget_yuan=11999,weight_g=1500),dict(weight_g=2270,ram_gb=16),
                       dict(ram_gb=16,ssd_label=512)])),
        ("我还是想要轻便的，内存改为至少16GB，硬盘改为至少512GB，预算、系统和重量要求保持不变，推荐一款。",
         dict(count=1,budget=8000,os="Windows",ram=16,disk=512,grams=1400)),
        ("就选这款，先确认配置。",dict(count=1,budget=8000,os="Windows",ram=16,disk=512,grams=1400,position=1)),
    ],
    "disk_interrupt": [
        ("8000以内，Windows 笔记本，内存至少16GB、硬盘至少1TB，重量不超过1.5公斤，给我推荐一款。",
         dict(count=0,budget=8000,os="Windows",ram=16,disk=1000,grams=1500,empty=True,
              adjustments=dict(budget_yuan=9499,weight_g=2270,ssd_label=512))),
        ("先查一下我的订单发货了吗？",dict(count=0,login=True)),
        ("回到选电脑，重量可以到2.3公斤，别的条件保持原样。推荐一个。",
         dict(count=1,budget=8000,os="Windows",ram=16,disk=1000,grams=2300)),
        ("就买你刚才推荐的，先给我看加购确认。",
         dict(count=1,budget=8000,os="Windows",ram=16,disk=1000,grams=2300,position=1)),
    ],
    "disk_another": [
        ("推荐一台苹果笔记本，预算8000元，硬盘至少512GB。",dict(count=1,budget=8000,os="macOS",disk=512)),
        ("保留系统、预算和硬盘要求，换一款其他机型。",
         dict(count=0,budget=8000,os="macOS",disk=512,new=True,empty=True,
              adjustments=dict(budget_yuan=8699,ssd_label=256))),
        ("如果预算提高到9000呢？选另一款。",dict(count=1,budget=9000,os="macOS",disk=512,new=True)),
    ],
    "disk_revise": [
        ("预算6000元，Mac 笔记本，硬盘至少512GB，推荐一台。",
         dict(count=0,budget=6000,os="macOS",disk=512,empty=True,
              adjustments=dict(budget_yuan=7499,ssd_label=256))),
        ("我改主意了，硬盘256GB可以，预算不变，帮我选一台。",dict(count=1,budget=6000,os="macOS",disk=256)),
    ],
}


# 跨任务时保留原推荐槽位。核价的目标由标注指定，不从助手返回的 SKU 反推。
CONTINUITY = {
    "original_after_stock": [
        ("8000元以内给我推荐两款不同型号的笔记本", dict(count=2, budget=8000)),
        ("只看第二款的库存，给我它的商品卡", dict(count=1, budget=8000, inspect_position=2)),
        ("买原来推荐的第一款，先给我确认配置", dict(count=1, budget=8000, position=1)),
    ],
    "inspected_after_stock": [
        ("预算8000元，给我两款不同型号笔记本", dict(count=2, budget=8000)),
        ("只查第二台的库存，展示这台的商品卡", dict(count=1, budget=8000, inspect_position=2)),
        ("我要刚刚单独查库存那台，先看看加购预览", dict(count=1, budget=8000, position=2)),
    ],
    "guide_after_version_reply": [
        ("Inventor 安装需要多少硬盘空间？", dict(count=0, ask_version=True)),
        ("2026", cited("inv_storage")),
        ("那显存呢？", cited("inv_gpu")),
    ],
    "engine_platform_swap": [
        ("UE 5.6 在 Windows 上用 Nanite 有什么要求？", cited("ue_win_nanite")),
        ("换成 Mac 呢？", cited("ue_mac_nanite")),
    ],
    "guide_then_pick": [
        ("预算8000元，推荐两款不同型号的笔记本", dict(count=2, budget=8000)),
        ("先查第二台库存，只给我看这一款", dict(count=1, budget=8000, inspect_position=2)),
        ("Inventor 2026 要多少安装空间？", cited("inv_storage")),
        ("我决定选原先推荐的第一款，先确认加购", dict(count=1, budget=8000, position=1)),
    ],
}
