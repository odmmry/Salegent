"""新类别仅配置在模拟商城。业务代码从 HTTP schema 接口读取字段。"""

NEW = {
    "purifier": (
        "空气净化器",
        1600,
        ("airflow_m3h", "洁净空气量", "m³/h", 250, 50),
        ("noise_db", "噪声", "dB", 30, 5),
    ),
    "keyboard": (
        "机械键盘",
        650,
        ("key_count", "按键数", "个", 65, 6),
        ("weight_g", "重量", "g", 550, 100),
    ),
    "printer": (
        "便携打印机",
        900,
        ("resolution_dpi", "打印分辨率", "dpi", 200, 50),
        ("width_mm", "机身宽度", "mm", 85, 10),
    ),
    "camera": ("运动相机", 2000, ("frame_rate", "帧率", "fps", 30, 15), ("weight_g", "重量", "g", 75, 15)),
}
