"""D:\\贴纸库 接入层：1500 张 1024px 透明 PNG 贴纸，按中文名 + 语义标签检索。

目录结构：metadata/catalog.json 是索引，stickers/<分类>/<风格>/<编号>_<名称>.png 是素材。
只读索引和文件，不复制、不修改原始素材；库不存在时静默跳过，不影响出片。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

_CACHE: list[dict] | None = None


def _root() -> Path:
    env = os.environ.get("EDITROOM_STICKER_LIB")
    if env:
        return Path(env)
    bundled = Path(__file__).resolve().parents[1] / "assets" / "library" / "stickers"
    for guess in (bundled, Path("D:/贴纸库"), Path(__file__).resolve().parents[2] / "贴纸库"):
        if (guess / "metadata" / "catalog.json").is_file():
            return guess
    return bundled


def available() -> bool:
    return (_root() / "metadata" / "catalog.json").is_file()


def rows() -> list[dict]:
    """索引里的每条贴纸：名称、分类、风格、语义标签、文件路径。"""
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    root = _root()
    try:
        data = json.loads((root / "metadata" / "catalog.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 没装库或索引损坏就当没有
        _CACHE = []
        return _CACHE
    out: list[dict] = []
    for item in data.get("assets") or []:
        rel = str(item.get("relative_path") or "").replace("\\", "/")
        if not rel:
            continue
        path = root / rel
        if not path.is_file():
            continue
        name = str(item.get("name_zh") or "").strip()
        if not name:
            continue
        tags = [str(tag).strip() for tag in (item.get("semantic_tags") or []) if str(tag).strip()]
        out.append(
            {
                "name": name,
                "category": str(item.get("category") or "").strip(),
                "style": str(item.get("style") or "").strip(),
                "tags": tags,
                "path": path,
                "scale": float(item.get("default_scale") or 0.5),
            }
        )
    _CACHE = out
    return _CACHE


def name_map() -> dict[str, Path]:
    """中文名 → 文件；同名只留第一张。"""
    table: dict[str, Path] = {}
    for row in rows():
        table.setdefault(row["name"], row["path"])
    return table


def names() -> list[str]:
    return sorted(name_map())


# 口语别名：口播里的常用说法 → 贴纸分类。库里 1500 张的中文名是「波普辣椒」「脆皮烧肉」这种
# 设计名，台词说「辣」「新鲜」「性价比」时按名字对不上，靠这张表退到对应分类里挑。
ALIAS_CATEGORIES: dict[str, tuple[str, ...]] = {
    "食材与菜品": ("食材", "菜品", "菜", "肉", "猪脚", "猪蹄", "烧肉", "烤肉", "辣椒", "汤底", "汤",
                   "锅底", "火锅", "蘸水", "配料", "米饭", "面条", "米粉", "豆腐", "菌", "虾", "鱼",
                   "鸡", "鸭", "牛", "羊", "蛋", "水果", "甜品", "饮品", "饮料", "酒"),
    "味觉与质感": ("好吃", "入味", "鲜", "香", "甜", "酸", "辣", "麻", "脆", "嫩", "糯", "爽口",
                   "多汁", "劲道", "嚼劲", "浓郁", "清爽", "醇", "烫", "热乎", "满足", "过瘾", "开胃"),
    "烹饪与操作": ("现切", "现做", "现穿", "现捞", "下锅", "出锅", "翻炒", "爆炒", "油炸", "煎", "烤",
                   "蒸", "煮", "拌", "卤", "腌", "串", "刀工", "火候"),
    "优惠/价格/交易": ("性价比", "划算", "便宜", "实惠", "价格", "人均", "元", "块", "套餐", "团购",
                       "打折", "优惠", "满减", "免费", "送", "券", "秒杀", "限时", "抢", "会员"),
    "情绪/真实反应": ("老板", "老板娘", "师傅", "阿姨", "回头客", "排队", "爆满", "人多", "热闹",
                       "太香", "上头", "过头", "推荐", "必点", "爱吃", "喜欢", "惊喜"),
    "环境及探店路线": ("环境", "装修", "包间", "包厢", "停车", "位置", "地址", "导航", "门店", "院子",
                       "大厅", "二楼", "楼上", "门口", "街边", "商场", "广场", "座位"),
    "强调/视线引导": ("招牌", "特色", "第一", "超", "巨", "爆款", "王", "绝", "重点", "注意", "看这里"),
    "互动/结尾": ("关注", "点赞", "收藏", "评论", "下单", "打卡", "转发", "来吃", "走起", "安排"),
    "真实特效与氛围": ("热气", "蒸汽", "烟火气", "火焰", "闪光", "氛围", "灯光", "霓虹", "水花", "滋滋"),
    "节奏与转场": ("转场", "节奏", "镜头", "开场", "结尾", "卡点"),
}


ALIAS_NAMES: dict[str, tuple[str, ...]] = {
    "猪脚": ("软陶看这里星芒",),
    "猪蹄": ("软陶看这里星芒",),
    "卤味": ("软陶看这里星芒",),
    "百香果": ("百香果半切",),
    "汤底": ("热汤蒸汽",),
    "汤": ("热汤蒸汽",),
    "锅气": ("锅气升腾", "火焰颠锅"),
    "火锅": ("软陶蒸汽卷", "热汤蒸汽"),
    "柴火鸡": ("火焰颠锅",),
    "铁锅鸡": ("火焰颠锅",),
    "烤肉": ("夹子翻动烤肉", "波普火焰舌"),
    "现烤": ("波普火焰舌",),
    "五花肉": ("夹子翻动烤肉",),
    "自助": ("软陶看这里星芒",),
    "健身": ("波普闪电团",),
    "增肌": ("燃情波普火焰",),
    "塑形": ("银白闪电笔",),
    "器械": ("波普闪电团",),
    "团课": ("波普闪电团",),
    "淋浴": ("波普水滴群",),
    "补水": ("波普水滴群",),
    "大床房": ("软陶星芒",),
    "开业": ("纸屑彩带雨",),
    "意大利面": ("软陶卷意面叉",),
    "过山车": ("灿烂大笑爆花",),
    "开心": ("灿烂大笑爆花",),
    "好玩": ("灿烂大笑爆花",),
    "喜欢": ("软陶爱心",),
    "锅底": ("软陶蒸汽卷", "热汤蒸汽"),
    "酸菜锅": ("软陶蒸汽卷",),
    "清汤锅": ("软陶蒸汽卷",),
    "现切": ("软陶看这里星芒",),
    "鲜切": ("软陶看这里星芒",),
    "纹理": ("软陶放大镜",),
    "牛肉": ("软陶看这里星芒",),
    "爆炒": ("火焰颠锅",),
    "辣": ("波普辣椒", "小米辣火箭", "辣椒喷火娃"),
    "辣椒": ("波普辣椒", "小米辣火箭"),
    "价格": ("薄荷方孔钱袋", "靛蓝绒面钱袋"),
    "人均": ("薄荷方孔钱袋",),
    "套餐": ("薄荷双联礼券", "珊瑚三连优惠条"),
    "优惠": ("薄荷双联礼券", "珊瑚三连优惠条"),
    "性价比": ("珊瑚三连优惠条",),
    "划算": ("珊瑚三连优惠条",),
    "团购": ("金黄星章礼券", "薄荷双联礼券"),
    "停车": ("软陶停车咪表", "停车定位"),
    "排队": ("软陶排队围栏", "排队长龙爆发"),
    "人气": ("排队长龙爆发",),
    "点赞": ("漫画点赞冲拳",),
    "推荐": ("漫画点赞冲拳",),
    "啤酒": ("啤酒泡沫喷涌",),
    "地址": ("拼贴地图折页",),
    "导航": ("拼贴地图折页",),
    "位置": ("拼贴地图折页",),
    "好评": ("漫画五星喝彩",),
    "口碑": ("漫画五星喝彩",),
    "咖啡": ("软陶咖啡压粉器", "咖啡萃取滴流", "折纸外带咖啡杯"),
    "拿铁": ("咖啡豆香印", "咖啡萃取滴流"),
    "烘焙": ("软陶蛋糕转台", "软陶裱花袋"),
    "蛋糕": ("软陶橱窗蛋糕", "巧克力蛋糕"),
    "亲子": ("软陶爱心", "灿烂大笑爆花"),
    "遛娃": ("灿烂大笑爆花",),
    "乐园": ("灿烂大笑爆花", "爆米花桶"),
    "游乐场": ("灿烂大笑爆花",),
    "娃娃": ("灿烂大笑爆花",),
    "赛车": ("闪电爆闪",),
    "投篮": ("漫画点赞冲拳",),
    "游戏币": ("薄荷翡翠代币", "软陶金币叠"),
    "玩嗨": ("灿烂大笑爆花", "闪亮露齿笑"),
    "放电": ("闪电爆闪",),
    "限时": ("软陶沙漏",),
    "时间有限": ("琥珀沙漏计时器",),
    "省时": ("软陶沙漏",),
    "按时": ("铃铛提醒",),
    "咨询": ("拼贴对话框",),
    "私信": ("暖心信封纸偶",),
    "会计": ("软陶放大镜", "软陶省心算盘"),
    "记账": ("软陶省心算盘", "软陶放大镜"),
    "报税": ("软陶放大镜",),
    "年报": ("软陶放大镜",),
    "发票": ("软陶放大镜",),
    "合同": ("软陶放大镜",),
    "账目": ("软陶放大镜",),
    "报价": ("薄荷方孔钱袋",),
    "收费": ("薄荷方孔钱袋",),
    "住宿": ("软陶星芒", "拼贴地图折页"),
    "民宿": ("软陶星芒", "拼贴地图折页"),
    "美甲": ("软陶放大镜", "软陶星芒"),
    "穿戴甲": ("软陶星芒", "软陶放大镜"),
    "采光好": ("黄油小太阳",),
    "双床房": ("软陶星芒",),
    "焕新": ("六芒镜面星芒",),
    "款式多": ("星星眼闪光",),
    "上手快": ("闪电爆闪",),
    "轻松换": ("软陶爱心",),
    "反复使用": ("布贴点赞拇指",),
    "免费取消": ("布贴点赞拇指",),
    "很棒": ("软陶鼓掌双手",),
    "真香": ("星星眼闪光",),
    "开涮": ("热汤蒸汽",),
    "护肤": ("波普水滴群", "纸雕水滴皇冠"),
}


# 跨题材只共享表现用途，不把相似商品当成同一种实物。
_ROLE_TERMS = {
    "看细节": ("细节", "纹理", "做工", "看得见", "给你看", "消毒", "干净", "擦拭", "清洁",
             "测试", "检测", "检查", "手法", "材质", "质感", "效果", "对比", "证书"),
    "氛围": ("氛围", "星空", "灯光", "精致", "布置", "夜景", "仪式感", "宽敞", "舒适", "整洁", "环境", "开阔", "崭新", "庭院", "气派"),
    "动感": ("训练", "健身", "减脂", "有氧", "团课", "跑步", "冲刺", "发力", "运动", "速度", "节奏",
           "快捷", "方便", "便捷", "效率", "流程", "不用等"),
    "正向反应": ("开心", "喜欢", "好玩", "惊喜", "推荐", "满意", "专业", "贴心",
              "放心", "靠谱", "省心", "耐心", "好评", "划算", "过瘾", "管够", "随便拿", "无限享用"),
    "亮点": ("招牌", "特色", "亮点", "看这里", "重点", "挑战", "达成", "纪录",
           "一对一", "专属", "老店", "经验", "资质", "齐全", "不限", "几年"),
}
_ROLE_ICONS = {
    "看细节": ("软陶放大镜", "剪纸放大镜"),
    "氛围": ("软陶星芒", "六芒镜面星芒"),
    "动感": ("闪电爆闪", "银白闪电笔"),
    "正向反应": ("漫画点赞冲拳", "软陶爱心", "软陶鼓掌双手", "星星眼闪光"),
    "亮点": ("软陶看这里星芒",),
}


_DIRECT_CONTEXT = {
    # “高档型定位”是市场定位，不是地图落点；只有真的在说地址导航时才允许直接命中。
    "定位": ("地址", "导航", "位置", "在哪", "找得到", "地图", "停车"),
}


def semantic_candidates(text: str, names: set[str], limit: int = 8) -> list[str]:
    """按字面实物和跨题材用途的稀疏向量召回，排序不等于出片决定。"""
    roles = {role for role, terms in _ROLE_TERMS.items() if any(term in text for term in terms)}
    direct = {
        name for name in names
        if len(name) >= 2 and name in text
        and (name not in _DIRECT_CONTEXT or any(term in text for term in _DIRECT_CONTEXT[name]))
    }
    aliases = {name for word, options in ALIAS_NAMES.items() if len(word) >= 2 and word in text
               for name in options if name in names}
    scores = {name: 4 + min(len(name), 8) / 10 for name in direct}
    scores.update({name: 3 for name in aliases - direct})
    for role in roles:
        for index, name in enumerate(_ROLE_ICONS[role]):
            if name in names:
                # 用途是一位独热向量，和口播多热向量的点积命中后再按款式排序。
                scores.setdefault(name, 2 - index / 10)
    return sorted(scores, key=lambda name: (-scores[name], name))[:limit]


def general_icons(names: set[str]) -> list[str]:
    return [name for icons in _ROLE_ICONS.values() for name in icons if name in names]


def _windows(name: str) -> list[str]:
    """名字切成 2 字窗口：「脆皮烧肉」→ 脆皮/皮烧/烧肉，台词里出现任一段就算相关。"""
    return [name[index : index + 2] for index in range(max(0, len(name) - 1))]


def _score(row: dict, text: str) -> int:
    name = row["name"]
    if len(name) >= 2 and name in text:
        return 20 + min(len(name), 6)
    score = sum(9 for piece in set(_windows(name)) if piece in text)
    score += sum(3 for tag in row["tags"] if len(tag) >= 2 and tag in text)
    return min(score, 19)


def _by_category(category: str, avoid: set[str]) -> Path | None:
    return by_category(category, taken=avoid)


def match(text: str, avoid: set[str] | None = None) -> Path | None:
    """按口播词找最贴的一张：名字 → 名字片段 → 语义标签 → 口语别名分类。

    avoid 是本片已经用过的贴纸名字，尽量不重复同一个小图标。
    """
    if len(text) < 2:
        return None
    avoid = avoid or set()
    best: dict | None = None
    best_score = 0
    for row in rows():
        if row["path"].stem in avoid:
            continue
        score = _score(row, text)
        if score > best_score:
            best, best_score = row, score
    if best is not None and best_score >= 6:
        return best["path"]
    # 名字和标签都没命中：先按「口语词 → 指定贴纸名」精确兜底，再退回整类轮换
    table = name_map()
    for word in sorted(ALIAS_NAMES, key=len, reverse=True):
        if word not in text:
            continue
        for target in ALIAS_NAMES[word]:
            path = table.get(target)
            if path is not None and path.is_file() and path.stem not in avoid:
                return path
    for category, words in ALIAS_CATEGORIES.items():
        if any(len(word) >= 2 and word in text for word in words):
            picked = _by_category(category, avoid)
            if picked is not None:
                return picked
    return None


def by_category(category: str, offset: int = 0, taken: set | None = None) -> Path | None:
    """按分类轮换取一张（跳过本片已经用过的），保证贴纸跟花字的用途对得上。"""
    if not category:
        return None
    pool = [
        row for row in rows()
        if row["category"] == category and "空白" not in row["name"]  # 空白底版没内容，不贴
    ]
    # 贴纸是小图标，优先非「实物摄影」的风格；那一类整锅整盘的大图缩放后不像贴纸
    icons = [row for row in pool if row["style"] != "实物摄影"]
    pool = icons or pool
    if not pool:
        return None
    taken = taken or set()
    for step in range(min(len(pool), 12)):
        row = pool[(offset + step) % len(pool)]
        if row["path"].stem not in taken:
            return row["path"]
    return None


def sample_names(per_category: int = 8) -> list[str]:
    """每个分类取几个名字，给多模态模型当可选清单（库太大，全给会拖慢判断）。"""
    seen: dict[str, int] = {}
    out: list[str] = []
    for row in rows():
        count = seen.get(row["category"], 0)
        if count >= per_category:
            continue
        seen[row["category"]] = count + 1
        out.append(row["name"])
    return out


def stats() -> dict:
    rows_ = rows()
    return {
        "available": available(),
        "root": str(_root()),
        "count": len(rows_),
        "categories": sorted({row["category"] for row in rows_}),
    }
