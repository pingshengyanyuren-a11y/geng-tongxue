"""全国高校学术网关注册表与 800+ CARSI 联盟高校在线自动发现模块。

特性：
1. 内置国内多所代表性高校的精确门户地址、英文名与官方 CARSI IdP EntityID；
2. 支持首次按需从公开 CARSI 高校目录（`fsso.wanfangdata.com.cn` / `wayf.springernature.com`）
   自动同步并本地缓存全国 800+ 所高校的中文名、拼音与标准 `idp_entity_id`，
   实现全国任意 CARSI 高校像 `gh auth login` 一样输入校名/简称/拼音即刻匹配！
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re

from bs4 import BeautifulSoup
import httpx

from campus_auth.models import CampusAuthError, CampusAuthErrorCode, UniversityProfile

# 内置高频高校精选字典（包含精确门户入口与官方 CARSI Shibboleth IdP EntityID）
BUILTIN_UNIVERSITIES: list[UniversityProfile] = [
    UniversityProfile(
        name_zh="清华大学",
        name_en="Tsinghua University",
        pinyin="qinghuadaxue",
        aliases=["清华", "thu", "tsinghua"],
        idp_entity_id="https://idp.tsinghua.edu.cn/idp/shibboleth",
        portal_url="https://info.tsinghua.edu.cn/",
        library_url="https://lib.tsinghua.edu.cn/",
    ),
    UniversityProfile(
        name_zh="北京大学",
        name_en="Peking University",
        pinyin="beijingdaxue",
        aliases=["北大", "pku", "peking"],
        idp_entity_id="https://idp.pku.edu.cn/idp/shibboleth",
        portal_url="https://portal.pku.edu.cn/",
        library_url="https://www.lib.pku.edu.cn/",
    ),
    UniversityProfile(
        name_zh="浙江大学",
        name_en="Zhejiang University",
        pinyin="zhejiangdaxue",
        aliases=["浙大", "zju"],
        idp_entity_id="https://idp.zju.edu.cn/idp/shibboleth",
        portal_url="https://zjuam.zju.edu.cn/",
        library_url="https://libweb.zju.edu.cn/",
    ),
    UniversityProfile(
        name_zh="南京大学",
        name_en="Nanjing University",
        pinyin="nanjingdaxue",
        aliases=["南大", "nju"],
        idp_entity_id="https://idp.nju.edu.cn/idp/shibboleth",
        portal_url="https://ehall.nju.edu.cn/",
        library_url="https://lib.nju.edu.cn/",
    ),
    UniversityProfile(
        name_zh="东南大学",
        name_en="Southeast University",
        pinyin="dongnandaxue",
        aliases=["东大", "seu"],
        idp_entity_id="https://idp.seu.edu.cn/idp/shibboleth",
        portal_url="https://ehall.seu.edu.cn/",
        library_url="https://lib.seu.edu.cn/",
    ),
    UniversityProfile(
        name_zh="上海交通大学",
        name_en="Shanghai Jiao Tong University",
        pinyin="shanghaijiaotongdaxue",
        aliases=["上交", "上海交大", "sjtu"],
        idp_entity_id="https://idp.sjtu.edu.cn/idp/shibboleth",
        portal_url="https://my.sjtu.edu.cn/",
        library_url="https://www.lib.sjtu.edu.cn/",
    ),
    UniversityProfile(
        name_zh="复旦大学",
        name_en="Fudan University",
        pinyin="fudandaxue",
        aliases=["复旦", "fdu", "fudan"],
        idp_entity_id="https://idp.fudan.edu.cn/idp/shibboleth",
        portal_url="https://ehall.fudan.edu.cn/",
        library_url="https://library.fudan.edu.cn/",
    ),
    UniversityProfile(
        name_zh="武汉大学",
        name_en="Wuhan University",
        pinyin="wuhandaxue",
        aliases=["武大", "whu"],
        idp_entity_id="https://idp.whu.edu.cn/idp/shibboleth",
        portal_url="https://ehall.whu.edu.cn/",
        library_url="https://www.lib.whu.edu.cn/",
    ),
    UniversityProfile(
        name_zh="华中科技大学",
        name_en="Huazhong University of Science and Technology",
        pinyin="huazhongkejidaxue",
        aliases=["华科", "hust"],
        idp_entity_id="https://idp.hust.edu.cn/idp/shibboleth",
        portal_url="https://one.hust.edu.cn/",
        library_url="https://www.lib.hust.edu.cn/",
    ),
    UniversityProfile(
        name_zh="天津大学",
        name_en="Tianjin University",
        pinyin="tianjindaxue",
        aliases=["天大", "tju"],
        idp_entity_id="https://idp.tju.edu.cn/idp/shibboleth",
        portal_url="http://e.tju.edu.cn/",
        library_url="http://www.lib.tju.edu.cn/",
    ),
    UniversityProfile(
        name_zh="同济大学",
        name_en="Tongji University",
        pinyin="tongjidaxue",
        aliases=["同济", "tongji"],
        idp_entity_id="https://idp.tongji.edu.cn/idp/shibboleth",
        portal_url="https://myportal.tongji.edu.cn/",
        library_url="https://www.lib.tongji.edu.cn/",
    ),
    UniversityProfile(
        name_zh="中山大学",
        name_en="Sun Yat-sen University",
        pinyin="zhongshandaxue",
        aliases=["中大", "sysu"],
        idp_entity_id="https://idp.sysu.edu.cn/idp/shibboleth",
        portal_url="https://portal.sysu.edu.cn/",
        library_url="https://library.sysu.edu.cn/",
    ),
]


def get_campus_auth_home() -> Path:
    """获取校园认证底座的状态目录（支持环境变量 CAMPUS_AUTH_HOME 或复用 SCHOLAR_BRIDGE_HOME）。"""
    env_dir = os.environ.get("CAMPUS_AUTH_HOME") or os.environ.get("SCHOLAR_BRIDGE_HOME")
    base = Path(env_dir).expanduser().resolve() if env_dir else (Path.home() / ".scholar-bridge").resolve()
    base.mkdir(parents=True, exist_ok=True)
    return base


def _get_cached_directory_path() -> Path:
    return get_campus_auth_home() / "carsi_universities_cache.json"


def sync_national_carsi_directory(force: bool = False) -> list[UniversityProfile]:
    """从公开 CARSI 高校目录同步全国 800+ 所高校的中文名、拼音与官方 Shibboleth IdP EntityID。"""
    cache_file = _get_cached_directory_path()
    if cache_file.exists() and not force:
        try:
            raw_list = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(raw_list, list) and len(raw_list) > 50:
                return [UniversityProfile.model_validate(item) for item in raw_list]
        except Exception:
            pass

    merged: dict[str, UniversityProfile] = {u.name_zh: u for u in BUILTIN_UNIVERSITIES}
    try:
        with httpx.Client(
            timeout=10.0,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) CampusAuth/0.2"},
        ) as client:
            resp = client.get("https://fsso.wanfangdata.com.cn/")
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "lxml")
                for opt in soup.select("select#entityID option"):
                    idp = str(opt.get("value") or "").strip()
                    zh_name = opt.get_text(" ", strip=True)
                    py = str(opt.get("pinyin") or "").strip().lower()
                    if not idp or not zh_name or not idp.startswith("http"):
                        continue
                    if zh_name in merged:
                        existing = merged[zh_name]
                        if not existing.idp_entity_id:
                            existing.idp_entity_id = idp
                        if not existing.pinyin and py:
                            existing.pinyin = py
                    else:
                        # 自动从域名推导高校简称（例如 https://idp.jiangnan.edu.cn/... -> jiangnan）
                        m_abbr = re.search(r"idp[-.]?(?:lib\.)?([a-z0-9]+)\.edu", idp.lower())
                        aliases = [m_abbr.group(1)] if m_abbr else []
                        merged[zh_name] = UniversityProfile(
                            name_zh=zh_name,
                            pinyin=py,
                            aliases=aliases,
                            idp_entity_id=idp,
                        )
        result_list = list(merged.values())
        if len(result_list) > len(BUILTIN_UNIVERSITIES):
            cache_file.write_text(
                json.dumps([u.model_dump() for u in result_list], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return result_list
    except Exception:
        return list(merged.values())


def search_universities(query: str, limit: int = 10, allow_network_sync: bool = True) -> list[UniversityProfile]:
    """按中文校名、英文名、简称或拼音检索匹配的全国高校列表。"""
    q = query.strip().lower()
    if not q:
        return BUILTIN_UNIVERSITIES[:limit]

    def _match_from_pool(pool: list[UniversityProfile]) -> list[tuple[int, UniversityProfile]]:
        scored: list[tuple[int, UniversityProfile]] = []
        for u in pool:
            zh_low = u.name_zh.lower()
            en_low = u.name_en.lower()
            aliases_low = [a.lower() for a in u.aliases]
            if q == zh_low or q == en_low or q in aliases_low or q == u.pinyin:
                scored.append((100, u))
            elif zh_low.startswith(q) or u.pinyin.startswith(q):
                scored.append((80, u))
            elif q in zh_low or (en_low and q in en_low) or any(q in a for a in aliases_low) or (u.pinyin and q in u.pinyin):
                scored.append((60, u))
        scored.sort(key=lambda pair: (-pair[0], len(pair[1].name_zh)))
        return scored

    # 优先在内置精选库匹配；未命中或命中不足时自动同步全国 800+ CARSI 高校总目录
    builtin_hits = _match_from_pool(BUILTIN_UNIVERSITIES)
    if builtin_hits and builtin_hits[0][0] == 100:
        return [u for _, u in builtin_hits[:limit]]

    pool = sync_national_carsi_directory() if allow_network_sync else BUILTIN_UNIVERSITIES
    all_hits = _match_from_pool(pool)
    return [u for _, u in all_hits[:limit]]


def resolve_university(query: str, allow_network_sync: bool = True) -> UniversityProfile:
    """解析单个高校标识为精确的 UniversityProfile，未找到时抛出带建议的异常。"""
    matches = search_universities(query, limit=5, allow_network_sync=allow_network_sync)
    if not matches:
        raise CampusAuthError(
            CampusAuthErrorCode.SCHOOL_NOT_FOUND,
            f"未能在全国高校目录中匹配到 '{query}'。",
            action_hint="请输入学校中文全称（如 '清华大学'），或使用 `campus-auth schools <关键词>` 搜索全国 800+ CARSI 高校列表。",
        )
    return matches[0]
