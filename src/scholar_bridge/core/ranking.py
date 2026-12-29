"""科研评价标签识别与权威期刊分级匹配公共模块。

支持两种来源的标签融合：
1. 页面原生标识提取（如知网详情页展示的“北大核心”“CSSCI”“CSCD”“EI”“SCI”“AMI”等徽标）；
2. 本地内置代表性高水平中文顶刊与 CCF 推荐中文科技期刊字典自动增强打标（支持用户自定义扩展 JSON）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from scholar_bridge.core.config import get_home_dir

# 标准化的期刊等级标签映射表（统一不同数据库的叫法）
TAG_NORMALIZATION_MAP: dict[str, str] = {
    "北大核心": "北大核心",
    "中文核心": "北大核心",
    "中文核心期刊": "北大核心",
    "pkucore": "北大核心",
    "hx": "北大核心",
    "cssci": "CSSCI",
    "南大核心": "CSSCI",
    "中文社会科学引文索引": "CSSCI",
    "cscd": "CSCD",
    "中国科学引文数据库": "CSCD",
    "ei": "EI",
    "工程索引": "EI",
    "sci": "SCI",
    "科学引文索引": "SCI",
    "ssci": "SSCI",
    "ami": "AMI核心",
    "科技核心": "中国科技核心",
    "统计源": "中国科技核心",
    "wj": "WJ世界期刊影响力指数",
}

# 内置高频计算机/人工智能/管理/社科中文权威顶刊与 CCF 中文分级示范字典
# 用户可在 ~/.scholar-bridge/custom_rankings.json 中无限扩充
BUILTIN_VENUE_RANKINGS: dict[str, list[str]] = {
    "计算机学报": ["CCF-T1中文", "北大核心", "CSCD", "EI"],
    "软件学报": ["CCF-T1中文", "北大核心", "CSCD", "EI"],
    "计算机研究与发展": ["CCF-T1中文", "北大核心", "CSCD", "EI"],
    "中国科学:信息科学": ["CCF-T1中文", "北大核心", "CSCD"],
    "中国科学：信息科学": ["CCF-T1中文", "北大核心", "CSCD"],
    "自动化学报": ["CCF-T1中文", "北大核心", "CSCD", "EI"],
    "电子学报": ["CCF-T1中文", "北大核心", "CSCD", "EI"],
    "通信学报": ["CCF-T1中文", "北大核心", "CSCD", "EI"],
    "模式识别与人工智能": ["CCF-T2中文", "北大核心", "CSCD"],
    "中文信息学报": ["CCF-T2中文", "北大核心", "CSCD"],
    "计算机科学与探索": ["CCF-T2中文", "北大核心", "CSCD"],
    "计算机科学": ["CCF-T2中文", "北大核心", "CSCD"],
    "计算机应用": ["CCF-T2中文", "北大核心", "CSCD"],
    "计算机工程与应用": ["CCF-T2中文", "北大核心", "CSCD"],
    "小型微型计算机系统": ["CCF-T2中文", "北大核心", "CSCD"],
    "数据分析与知识发现": ["北大核心", "CSSCI", "CSCD"],
    "图书情报工作": ["北大核心", "CSSCI"],
    "中国图书馆学报": ["北大核心", "CSSCI"],
    "情报学报": ["北大核心", "CSSCI", "CSCD"],
    "管理世界": ["北大核心", "CSSCI"],
    "经济研究": ["北大核心", "CSSCI"],
    "中国社会科学": ["北大核心", "CSSCI"],
    "教育研究": ["北大核心", "CSSCI"],
    "清华大学学报(自然科学版)": ["北大核心", "CSCD", "EI"],
    "浙江大学学报(工学版)": ["北大核心", "CSCD", "EI"],
    # 水利 / 土木 / 环境 / 海洋领域权威中文核心期刊（弥补部分知网详情页隐藏静态核心徽标）
    "水利学报": ["水利顶刊", "北大核心", "CSCD", "EI"],
    "水科学进展": ["水利顶刊", "北大核心", "CSCD", "EI"],
    "水利水电科技进展": ["北大核心", "CSCD"],
    "水力发电学报": ["北大核心", "CSCD"],
    "水利水电技术(中英文)": ["北大核心"],
    "人民长江": ["北大核心"],
    "人民黄河": ["北大核心"],
    "中国农村水利水电": ["北大核心"],
    "水文": ["北大核心", "CSCD"],
    "泥沙研究": ["北大核心", "CSCD"],
    "岩土工程学报": ["土木顶刊", "北大核心", "CSCD", "EI"],
    "岩石力学与工程学报": ["土木顶刊", "北大核心", "CSCD", "EI"],
    "岩土力学": ["北大核心", "CSCD", "EI"],
    "土木工程学报": ["土木顶刊", "北大核心", "CSCD", "EI"],
    "建筑结构学报": ["北大核心", "CSCD", "EI"],
    "环境科学": ["北大核心", "CSCD", "EI"],
    "中国环境科学": ["北大核心", "CSCD", "EI"],
    "环境科学学报": ["北大核心", "CSCD"],
    "地理学报": ["北大核心", "CSSCI", "CSCD"],
    "测绘学报": ["北大核心", "CSCD", "EI"],
    # 国际综合性与计算机 / AI 顶刊顶会（CCF-A / SCI 1区 Top，大小写不敏感匹配）
    "nature": ["Nature正刊", "SCI-1区Top"],
    "science": ["Science正刊", "SCI-1区Top"],
    "nature communications": ["SCI-1区Top"],
    "science advances": ["SCI-1区Top"],
    "proceedings of the national academy of sciences": ["PNAS", "SCI-1区Top"],
    "ieee transactions on pattern analysis and machine intelligence": ["CCF-A", "SCI-1区Top"],
    "international journal of computer vision": ["CCF-A", "SCI-1区Top"],
    "ieee transactions on knowledge and data engineering": ["CCF-A", "SCI-1区Top"],
    "artificial intelligence": ["CCF-A", "SCI-1区Top"],
    "journal of machine learning research": ["CCF-A", "SCI-1区Top"],
    "ieee transactions on information forensics and security": ["CCF-A", "SCI-1区Top"],
    "acm computing surveys": ["SCI-1区Top"],
    "neural information processing systems": ["CCF-A", "NeurIPS"],
    "international conference on machine learning": ["CCF-A", "ICML"],
    "international conference on learning representations": ["CCF-A", "ICLR"],
    "computer vision and pattern recognition": ["CCF-A", "CVPR"],
    "association for computational linguistics": ["CCF-A", "ACL"],
    "aaai conference on artificial intelligence": ["CCF-A", "AAAI"],
    # 国际水文水资源 / 地球科学 / 环境 / 土木顶刊（SCI 1区 Top / 2区，贴合水利与理工科双语调研）
    "water resources research": ["水利国际顶刊", "SCI-1区Top", "AGU"],
    "journal of hydrology": ["水利国际顶刊", "SCI-1区Top"],
    "hydrology and earth system sciences": ["SCI-1区Top", "HESS"],
    "advances in water resources": ["SCI-1区Top"],
    "water research": ["环境水利顶刊", "SCI-1区Top"],
    "environmental science & technology": ["环境国际顶刊", "SCI-1区Top"],
    "remote sensing of environment": ["遥感国际顶刊", "SCI-1区Top"],
    "earth system science data": ["SCI-1区Top"],
    "nature climate change": ["SCI-1区Top"],
    "nature water": ["水利国际顶刊", "SCI-1区Top"],
    "geophysical research letters": ["SCI-1区Top", "AGU"],
    "journal of cleaner production": ["SCI-1区Top"],
    "science of the total environment": ["SCI-1区Top"],
    "coastal engineering": ["海岸工程顶刊", "SCI-1区Top"],
    "ocean engineering": ["SCI-2区Top"],
    "geotechnique": ["岩土国际顶刊", "SCI-1区Top"],
    "journal of geotechnical and geoenvironmental engineering": ["岩土权威期刊", "ASCE"],
}


def normalize_venue_name(venue: str) -> str:
    """规范化期刊名（去除首尾空白及多余书名号，统一全角括号）。"""
    cleaned = venue.strip().strip("《》")
    cleaned = cleaned.replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", " ", cleaned)


def load_custom_venue_rankings() -> dict[str, list[str]]:
    """加载用户自定义的期刊分级扩展字典（若存在）。"""
    custom_path: Path = get_home_dir() / "custom_rankings.json"
    if not custom_path.exists():
        return {}
    try:
        raw = json.loads(custom_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {normalize_venue_name(str(k)): [str(x) for x in v] for k, v in raw.items() if isinstance(v, list)}
    except Exception:
        pass
    return {}


def enrich_quality_tags(venue: str, raw_tags: list[str] | None = None) -> list[str]:
    """合并页面提取的原始收录标签与本地权威期刊分级目录，返回去重保序的标签列表。"""
    result: list[str] = []
    seen: set[str] = set()

    def _add(tag: str) -> None:
        t = tag.strip()
        if not t:
            return
        mapped = TAG_NORMALIZATION_MAP.get(t.lower(), TAG_NORMALIZATION_MAP.get(t, t))
        if mapped not in seen:
            seen.add(mapped)
            result.append(mapped)

    for raw in raw_tags or []:
        # 支持按空格、逗号、斜杠拆分复合标签文本
        for token in re.split(r"[,，/、|\s]+", raw):
            if token:
                _add(token)

    norm_venue = normalize_venue_name(venue)
    if norm_venue:
        for tag in BUILTIN_VENUE_RANKINGS.get(norm_venue, []):
            _add(tag)
        for tag in BUILTIN_VENUE_RANKINGS.get(norm_venue.lower(), []):
            _add(tag)
        custom_map = load_custom_venue_rankings()
        for tag in custom_map.get(norm_venue, []):
            _add(tag)
        for tag in custom_map.get(norm_venue.lower(), []):
            _add(tag)

    return result
