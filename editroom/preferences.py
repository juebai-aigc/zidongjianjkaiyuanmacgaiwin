"""本地剪辑偏好档案：记录反馈，保存可解释的偏好和 API 归纳结果。"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any


LABELS = {
    "pace": "节奏", "caption_style": "字幕样式", "flower_density": "花字密度",
    "sticker_density": "贴纸密度", "music_style": "音乐风格", "notes": "其他偏好",
}

STANDARD = '按口播自然收尾，保护尾音，平滑孤立短镜；简体字幕逐句复核；花字取原词，贴纸按语义避脸避字，不凑数。'
INDUSTRIES = {
    '餐饮': '火锅 烤肉 烧烤 锅底 鸭肠 牛肉 餐厅 餐馆 烤鱼 菜品 小吃 串串 柴火鸡 铁锅鸡 干锅鱼 烤全羊',
    '烘焙饮品': '咖啡 拿铁 蛋糕 烘焙 奶茶 面包 甜品 果茶',
    '美业': '穿戴甲 美甲 美睫 美发 烫染 皮肤管理 头疗 脱毛',
    '住宿': '酒店 民宿 度假村 客房 双床房 大床房 入住 含双早',
    '财税': '会计 记账 建账 报税 财税 代理记账 年报 税务 注册公司 申报',
    '亲子娱乐': '亲子 遛娃 乐园 游戏币 抓娃娃 投篮机 蹦床 海洋球 娱乐中心',
    '健身': '健身 私教 团课 减脂 体测 塑形 健身房',
    '宠物': '宠物 寄养 驱虫 猫咪 狗狗 猫粮',
    '汽车服务': '洗车 汽修 汽车 换胎 机油 镀晶 车膜',
    '口腔': '口腔 洗牙 补牙 正畸 种植牙 牙科',
    '摄影': '摄影 写真 婚纱照 精修 妆造 影楼',
}
# 只记录已认可样片的通用特征，不把单店事实、价格或片长当成行业规则。
EXAMPLES = {
    '美业': (['穿戴甲', '美甲', '款式多'], ['闪电爆闪', '软陶爱心', '布贴点赞拇指']),
    '住宿': (['庭院', '采光好', '免费取消'], ['纸屑彩带雨', '黄油小太阳', '布贴点赞拇指']),
    '财税': (['会计', '注册公司', '专职会计'], ['软陶放大镜', '拼贴对话框', '铃铛提醒', '暖心信封纸偶']),
}


def catalog(path=None):
    terms = dict(INDUSTRIES)
    for name, group in load(path)['industries'].items():
        if name not in terms:
            active = [s for s in group['samples'].values() if s.get('outcome') in ('checked', 'accepted')]
            words = dict.fromkeys(t for s in reversed(active) for t in s.get('terms', []))
            terms[name] = ' '.join([name, *list(words)[:40]]) if active else ''
    return terms


def classify(name, text, *, path=None):
    scores = {}
    for industry, terms in catalog(path).items():
        scores[industry] = sum(len(w) * (3 * (w in name) + (w in text)) for w in terms.split())
    best = max(scores.values())
    return max(scores, key=scores.get) if best and list(scores.values()).count(best) == 1 else '通用'


def _business_word(word):
    return (isinstance(word, str) and re.fullmatch(r'[一-龥]{2,8}', word)
            and word not in {'通用','其他','未知','综合','不确定','无法判断','服务','优惠','专业','品质','顾客','欢迎','体验','活动','套餐','推荐','品牌','行业','产品','门店','探店','商家'}
            and not word.endswith(('有限公司','旗舰店','分店','路','街','号')))


def resolve_industry(name, lines, proposal, *, path=None):
    text = ' '.join(lines)
    local = classify(name, text, path=path)
    if not isinstance(proposal, dict):
        return local, []
    label, words = proposal.get('name'), proposal.get('terms')
    if not _business_word(label) or not isinstance(words, list):
        return local, []
    terms = []
    for word in words[:8]:
        if (_business_word(word) and word in text and word != label and word not in name
                and not any(word in t or t in word for t in terms)):
            terms.append(word)
    known = catalog(path)
    if label in known:
        if local == '通用' or local == label or label in name:
            if label in name or label in text or any(w in text for w in known[label].split()):
                return label, terms
        return local, []
    if len(terms) < 2 or (name.startswith(label) and label not in text):
        return local, []
    # 同义名称优先复用已积累的业务词，不能因一家店换了说法就拆成两个行业。
    matches = [k for k, vocab in known.items() if len(set(vocab.split()).intersection(terms)) >= 2]
    if len(matches) == 1:
        return matches[0], terms
    if local != '通用':
        vocab = known[local].split()
        if any(w in name for w in vocab) or (label not in name + text and sum(w in text for w in vocab) >= 2):
            return local, []
    return label, terms


DEFAULT_PROFILE = {
    "version": 2,
    "standard": STANDARD,
    "industries": {name: {"profile": {}, "samples": {
        'baseline': {'time': '已认可样片', 'outcome': 'accepted', 'flowers': EXAMPLES[name][0], 'stickers': EXAMPLES[name][1]}
    } if name in EXAMPLES else {}} for name in INDUSTRIES},
    "feedback": [],
    "profile": {},
    "suggestions": [],
}


def profile_path() -> Path:
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    return root / "Editroom" / "preferences.json"


def load(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else profile_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return json.loads(json.dumps(DEFAULT_PROFILE))
    if not isinstance(data, dict):
        return json.loads(json.dumps(DEFAULT_PROFILE))
    result = json.loads(json.dumps(DEFAULT_PROFILE))
    groups = result['industries']
    result.update(data)
    if isinstance(data.get('industries'), dict):
        for name, item in data['industries'].items():
            if not isinstance(item, dict):
                continue
            if name not in groups and _business_word(name) and isinstance(item.get('samples'), dict):
                groups[name] = {'profile': {}, 'samples': {}}
            if name in groups:
                if isinstance(item.get('profile'), dict):
                    groups[name]['profile'] = item['profile']
                if isinstance(item.get('samples'), dict):
                    groups[name]['samples'].update(item['samples'])
    result.update(version=2, industries=groups, standard=STANDARD)
    if not isinstance(result.get("feedback"), list):
        result["feedback"] = []
    if not isinstance(result.get("profile"), dict):
        result["profile"] = {}
    if not isinstance(result.get("suggestions"), list):
        result["suggestions"] = []
    return result


def save(data: dict[str, Any], path: str | Path | None = None) -> Path:
    target = Path(path) if path is not None else profile_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)
    return target


def record_feedback(
    outcome: str,
    reason: str = "",
    note: str = "",
    *,
    context: dict[str, Any] | None = None,
    path: str | Path | None = None,
) -> dict[str, Any]:
    data = load(path)
    entry = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "outcome": outcome,
        "reason": reason,
        "note": note,
        "context": context or {},
    }
    industry = entry['context'].get('industry')
    sample = entry['context'].get('sample')
    if industry in data['industries'] and sample in data['industries'][industry]['samples']:
        data['industries'][industry]['samples'][sample]['outcome'] = outcome
    data["feedback"].append(entry)
    data["feedback"] = data["feedback"][-200:]
    save(data, path)
    return entry


def apply_suggestion(suggestion: dict[str, Any], *, path: str | Path | None = None, industry='通用') -> dict[str, Any]:
    data = load(path)
    profile = data['profile'] if industry == '通用' else data['industries'][industry]['profile']
    for key, value in suggestion.get("preferences", {}).items():
        if key in {"pace", "caption_style", "flower_density", "sticker_density", "music_style", "notes"}:
            profile[key] = value
    data["suggestions"].append({
        "industry": industry,
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": str(suggestion.get("summary") or ""),
        "preferences": dict(suggestion.get("preferences") or {}),
    })
    data["suggestions"] = data["suggestions"][-50:]
    save(data, path)
    return data


def feedback_for(data, industry):
    return [row for row in data['feedback'] if row.get('context', {}).get('industry', '通用') == industry]


def observe(industry, source, flowers, stickers, *, path=None, terms=()):
    import uuid
    data = load(path)
    terms = list(dict.fromkeys(t for t in terms if _business_word(t)))
    if industry not in data['industries']:
        if not _business_word(industry) or len(terms) < 2:
            return
        data['industries'][industry] = {'profile': {}, 'samples': {}}
    group = data['industries'][industry]
    samples = group['samples']
    key = uuid.uuid5(uuid.NAMESPACE_URL, str(Path(source).resolve()).casefold()).hex
    if samples.get(key, {}).get('outcome') in ('accepted', 'revision', 'rejected'):
        return
    samples.pop(key, None)
    samples[key] = {'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'outcome': 'checked',
                    'flowers': sorted(set(flowers)), 'stickers': sorted(set(stickers)), 'terms': terms}
    if len(samples) > 80:
        del samples[next(k for k in samples if k != 'baseline')]
    save(data, path)


def guidance(industry, path=None):
    from collections import Counter
    data = load(path)
    group = data['industries'].get(industry, {})
    profile = {**data['profile'], **group.get('profile', {})}
    scores = {'flowers': Counter(), 'stickers': Counter()}
    samples = group.get('samples', {})
    for sample in samples.values():
        weight = {'accepted': 4, 'checked': 1}.get(sample['outcome'], 0)
        for field, counts in scores.items():
            for term in sample[field]:
                counts[term] += weight
    # 只用本行业最近的明确节奏反馈调整干预范围；不因满意而取消单帧保护。
    minimum = 1.
    for entry in reversed(feedback_for(data, industry)):
        if entry.get('reason') not in ('闪切', '镜头', '节奏'):
            continue
        if entry.get('outcome') == 'accepted':
            break
        if entry.get('reason') == '闪切' or re.search('跳帧|闪切|一闪|太快|太短', entry.get('note','')):
            minimum = 1.2
            break
    return {**scores, 'profile': profile, 'count': len(samples), 'short_shot': minimum}


def density(guide, key):
    import re
    value = str(guide.get('profile', {}).get(key, ''))
    if re.search('减少|少一些|少一点|低密度|稀疏|精简|偏少|low|sparse', value):
        return -1
    if re.search('增加|丰富|多一些|多一点|高密度|偏多|high|dense', value):
        return 1
    return 0


def summary(path=None, industry='通用'):
    guide = guidance(industry, path)
    values = '；'.join(f'{LABELS[k]}：{v}' for k,v in guide['profile'].items() if k in LABELS)
    return f"{industry} · {guide['count']} 条样本 · {len(feedback_for(load(path), industry))} 条反馈\n{STANDARD}\n{values}"
