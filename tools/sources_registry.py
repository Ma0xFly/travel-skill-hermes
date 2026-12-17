# -*- coding: utf-8 -*-
"""
sources_registry.py — travel-skill 信源注册表（声明式）

设计：
- 每个信源是一个 dict，声明 name/role/env_key/proxy/weight/enabled/callable
- _call_* 函数在 import 时不执行任何网络请求（惰性调用）
- 新增信源 = 在 ENGINES / TRAVEL_SOURCES 里加一个条目 + 一个 _call_* 函数，无需改调用方
- 优先级：weight 越大越靠前（Exa 中文内容密度实测优于 Tavily，故主力）
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.parse
import urllib.request

REQUEST_TIMEOUT = 12
UA = {"User-Agent": "travel-skill/1.1 (sources-registry)"}

_EXA_PROXY = "http://127.0.0.1:7897"  # Clash Verge 混合端口；无代理环境自动跳过 exa


def _load_env_fallback() -> None:
    """Hermes 终端子进程不继承 .env 的 key；registry 自行兜底加载（不覆盖已有值）。"""
    env_path = os.path.expanduser("~/.hermes/.env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    os.environ.setdefault(k.strip(), v.strip())
    except OSError:
        pass


_load_env_fallback()


def _http_get_json(url: str, timeout: int = REQUEST_TIMEOUT, proxy: str | None = None) -> dict:
    req = urllib.request.Request(url, headers=UA)
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        opener = urllib.request.build_opener(handler)
    else:
        opener = urllib.request.build_opener()
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------- Exa
def _call_exa(query: str, limit: int) -> list[dict]:
    """mcporter call exa.web_search_exa —— 返回带正文高亮的网页结果（失败重试一次）"""
    import subprocess
    import time

    env = dict(os.environ)
    env.setdefault("https_proxy", _EXA_PROXY)
    env.setdefault("http_proxy", _EXA_PROXY)
    cmd = ["mcporter", "call", "exa.web_search_exa", f"query={query}", f"numResults={limit}"]
    last_err = None
    for attempt in range(2):
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=40, env=env)
        if out.returncode == 0 and out.stdout.strip():
            if "rate limit" in out.stdout.lower() or "hit Exa's" in out.stdout:
                raise RuntimeError("exa 免费 MCP 额度已耗尽：创建自有 key https://dashboard.exa.ai/api-keys 后更新 mcporter 配置")
            items = _parse_exa_stdout(out.stdout)
            if items:
                return items
            last_err = "exa 返回无结果"
        else:
            last_err = f"exa exit={out.returncode}: {out.stderr[:160]}"
        if attempt == 0:
            time.sleep(3)
    raise RuntimeError(last_err or "exa empty")


def _parse_exa_stdout(text: str) -> list[dict]:
    """mcporter 文本输出 → 结构化结果；解析失败返回空列表（交给下一个引擎）"""
    items: list[dict] = []
    blocks = text.split("Title:")
    for b in blocks[1:]:
        lines = b.strip().splitlines()
        if not lines:
            continue
        title = lines[0].strip()
        url = highlight = ""
        for ln in lines[1:]:
            s = ln.strip()
            if s.startswith("URL:"):
                url = s[4:].strip()
            elif s.startswith("Highlights:"):
                highlight = " ".join(x.strip() for x in lines[lines.index(ln) + 1:] if x.strip())
                break
        if url:
            items.append({"title": title, "url": url, "snippet": highlight[:300]})
    return items


# ---------------------------------------------------------------- Tavily
def _call_tavily(query: str, limit: int) -> list[dict]:
    key = os.getenv("TAVILY_API_KEY", "")
    if not key:
        raise RuntimeError("TAVILY_API_KEY 未配置")
    body = json.dumps({"query": query, "max_results": limit, "search_depth": "basic"}).encode()
    req = urllib.request.Request(
        "https://api.tavily.com/search", data=body,
        headers={**UA, "Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        data = json.loads(resp.read().decode())
    return [
        {"title": r.get("title", ""), "url": r.get("url", ""), "snippet": (r.get("content") or "")[:300]}
        for r in data.get("results", [])
    ]


# ---------------------------------------------------------------- DuckDuckGo
def _call_duckduckgo(query: str, limit: int) -> list[dict]:
    params = {"q": query, "format": "json", "no_html": 1, "skip_disambig": 1}
    payload = _http_get_json(f"https://api.duckduckgo.com/?{urllib.parse.urlencode(params)}")
    items: list[dict] = []
    if payload.get("AbstractText"):
        items.append({"title": payload.get("Heading") or query,
                      "url": payload.get("AbstractURL", ""), "snippet": payload["AbstractText"]})

    def walk(entries: list):
        for e in entries:
            if len(items) >= limit:
                return
            if "Topics" in e:
                walk(e["Topics"])
            elif e.get("FirstURL"):
                items.append({"title": (e.get("Text") or "").split(" - ")[0],
                              "url": e["FirstURL"], "snippet": e.get("Text", "")})
    walk(payload.get("RelatedTopics", []))
    return items


# ---------------------------------------------------------------- agent-reach 统一入口
AGENT_REACH_BIN = os.environ.get("AGENT_REACH_BIN", "agent-reach")


def _reach(channel: str, action: str, *args: str, timeout: int = 90) -> dict:
    """跑一条 agent-reach 命令，返回 JSON 信封；失败抛 RuntimeError。

    平台适配层全部收在 agent-reach 里：35s 风控节流、后端降级链、登录态、
    错误码都在那边，本文件不再自己拼请求。
    """
    cmd = [AGENT_REACH_BIN, channel, action, *args]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise RuntimeError(
            "agent-reach 未安装。在 ~/Projects/Agent-Reach 按 README 建好环境并链到 PATH"
        ) from None
    try:
        payload = json.loads(out.stdout)
    except ValueError:
        raise RuntimeError(
            f"agent-reach {channel} {action} 非 JSON 输出：{(out.stdout or out.stderr)[:200]}"
        ) from None
    if not payload.get("ok"):
        err = payload.get("error") or {}
        raise RuntimeError(
            f"{channel} {action} {err.get('code')}: {(err.get('message') or '')[:160]}"
        )
    return payload


# ---------------------------------------------------------------- 小红书
def _call_xiaohongshu(query: str, limit: int) -> list[dict]:
    """小红书笔记：真实点赞/收藏/评论（热度=质量信号）。

    ⚠️ agent-reach 内置 35s 跨进程节流锁，每次 query 只发一次请求，禁止在循环里高频调用。
    """
    payload = _reach("xiaohongshu", "search", query, "--limit", str(limit), timeout=150)
    items = []
    for it in (payload.get("items") or [])[:limit]:
        raw = it.get("raw") or {}
        stat = (
            f"❤{raw.get('likes', '?')} ⭐{raw.get('collects', '?')} "
            f"💬{raw.get('comments', '?')} · @{raw.get('nickname') or it.get('author') or ''}"
        )
        items.append({
            "title": it.get("title") or "小红书笔记",
            "url": it.get("url") or raw.get("url", ""),
            "snippet": stat,
        })
    return items


# ---------------------------------------------------------------- B站
def _call_bilibili(query: str, limit: int) -> list[dict]:
    """B站视频搜索：播放量=热度信号，时长=深度信号。

    深度内容续接：bilibili_subtitle_text(bvid) 可把攻略视频字幕转全文。
    """
    payload = _reach("bilibili", "search", query, "--limit", str(limit), timeout=60)
    items = []
    for it in (payload.get("items") or [])[:limit]:
        raw = it.get("raw") or {}
        items.append({
            "title": it.get("title") or "B站视频",
            "url": it.get("url") or f"https://www.bilibili.com/video/{raw.get('bvid', '')}",
            "snippet": (
                f"▶{raw.get('play', '?')} · {raw.get('duration', '?')} "
                f"· UP:{raw.get('author') or it.get('author') or ''}"
            ),
        })
    return items


def bilibili_subtitle_text(bvid: str, part: int = 1, language: str = "ai-zh") -> str:
    """拉取 B 站视频字幕全文（agent-reach bilibili subtitle，默认带 [HH:MM:SS] 时间轴）。

    先试请求的语言，再退一步试 zh-Hans（B站人工字幕常见语种），都不行就抛异常，
    调用方自行降级到普通搜索。
    """
    last_error: RuntimeError | None = None
    for lang in dict.fromkeys([language, "zh-Hans"]):
        try:
            payload = _reach(
                "bilibili", "subtitle", bvid,
                "--part", str(part), "--language", lang, timeout=180,
            )
        except RuntimeError as exc:
            last_error = exc
            continue
        text = ((payload.get("items") or [{}])[0].get("text") or "").strip()
        if text:
            return text
        last_error = RuntimeError(f"字幕为空（{lang}）")
    raise last_error or RuntimeError("字幕为空")


# ---------------------------------------------------------------- 高德 POI
def _call_amap_poi(query: str, limit: int) -> list[dict]:
    """高德 POI 搜索（tools/amap_client.py）：评分/地址/类型结构化数据。

    需 env AMAP_KEY（Web服务类型）。query 建议「城市 + 关键词」连写，
    如「杭州 灵隐寺 门票」。
    """
    if not os.getenv("AMAP_KEY"):
        raise RuntimeError("AMAP_KEY 未配置")
    import amap_client  # 同目录 tools/，延迟导入避免无 key 时阻塞

    parts = query.split(maxsplit=1)
    city, keyword = (parts + [""][:2])[:2] if len(parts) == 2 else (parts[0], parts[0])
    result = amap_client.search_poi(keyword, city)
    if not result.ok:
        raise RuntimeError(f"amap: {result.error}")
    pois = result.data.get("pois", []) if isinstance(result.data, dict) else result.data
    import dataclasses

    items = []
    for p in (pois or [])[:limit]:
        if isinstance(p, dict):
            d = p
        elif dataclasses.is_dataclass(p):
            d = dataclasses.asdict(p)  # amap_client 返回 PoiItem dataclass
        else:
            continue
        name = d.get("name", "")
        addr = d.get("address") or d.get("district") or ""
        ptype = d.get("poi_type") or d.get("type") or ""
        if name:
            items.append({"title": name, "url": "", "snippet": f"📍{addr} · {ptype}"})
    return items


# ---------------------------------------------------------------- 和风天气
def _call_qweather(query: str, limit: int) -> list[dict]:
    """和风天气（实况+3天预报）。Console V4 起需专属 API Host。

    env: QWEATHER_KEY + QWEATHER_API_HOST（控制台→设置→API Host，
    形如 abc123.qweatherapi.com）。query 为城市名（中文）。
    """
    key = os.getenv("QWEATHER_KEY", "")
    host = os.getenv("QWEATHER_API_HOST", "").replace("https://", "").strip("/")
    if not key or not host:
        raise RuntimeError("QWEATHER_KEY / QWEATHER_API_HOST 未配置（V4 控制台获取专属 Host）")

    def _get(path: str, params: dict) -> dict:
        url = f"https://{host}{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                import gzip
                raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8"))

    geo = _get("/geo/v2/city/lookup", {"location": query, "key": key, "number": 1})
    loc = geo.get("location", [{}])[0]
    city_id, city_name = loc.get("id"), loc.get("name", query)
    now = _get("/v7/weather/now", {"location": city_id, "key": key})
    daily = _get("/v7/weather/3d", {"location": city_id, "key": key})

    n = now.get("now", {})
    out = [{"title": f"{city_name} 实时天气",
            "url": "https://www.qweather.com/",
            "snippet": f"{n.get('temp')}°C {n.get('text')} 湿度{n.get('humidity')}% 风{n.get('windDir')}{n.get('windScale')}级"}]
    for d in daily.get("daily", [])[:limit - 1 if limit > 1 else 1]:
        out.append({"title": f"{city_name} {d.get('fxDate')}",
                    "url": "https://www.qweather.com/",
                    "snippet": f"{d.get('textDay')} {d.get('tempMin')}~{d.get('tempMax')}°C 降水{d.get('precip')}mm"})
    return out


# ---------------------------------------------------------------- 抖音
_MC_DIR = os.path.expanduser("~/Projects/MediaCrawler")
_MC_DY_DATA = os.path.join(_MC_DIR, "data", "douyin", "jsonl")


def _mc_env() -> dict:
    """MediaCrawler 走国内站直连，剔除全部代理变量（含 all_proxy）。"""
    return {k: v for k, v in os.environ.items()
            if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}


def _call_douyin(query: str, limit: int, max_notes: int = 10, comments: bool = False) -> list[dict]:
    """MediaCrawler 抖音搜索（登录态已缓存在 browser_data/，无需重复扫码）。

    ⚠️ 慢速信源：每次调用拉起浏览器跑完整搜索，约 1 分钟；按点赞降序返回。
    comments=True 时同时抓一级评论（更慢，按需开）。抖音风控最严，勿高频。
    """
    import glob

    if not os.path.isdir(_MC_DIR):
        raise RuntimeError("MediaCrawler 不在 ~/Projects/MediaCrawler")
    subprocess.run(
        ["uv", "run", "main.py", "--platform", "dy", "--lt", "qrcode", "--type", "search",
         "--keywords", query, "--crawler_max_notes_count", str(max_notes),
         "--save_data_option", "jsonl", "--get_comment", "true" if comments else "false"],
        cwd=_MC_DIR, capture_output=True, text=True, timeout=300, env=_mc_env(),
    )
    files = sorted(glob.glob(os.path.join(_MC_DY_DATA, "search_contents_*.jsonl")),
                   key=os.path.getmtime)
    if not files:
        raise RuntimeError("douyin: 无输出文件（登录态可能失效，重跑一次扫码）")
    rows = []
    with open(files[-1], "r", encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            # ⚠️ 只保留本次关键词产出的行（同一日期文件会追加多次搜索的结果，防止跨词污染）
            if str(d.get("source_keyword", "")).strip() != query.strip():
                continue
            rows.append(d)

    def _int(v):
        try:
            return int(str(v).replace("w", "0000").replace(".", ""))
        except (ValueError, TypeError):
            return 0

    # jsonl 跨次运行追加，按 aweme_id 去重（保留点赞最高的一条）
    best: dict[str, dict] = {}
    for d in rows:
        aid = str(d.get("aweme_id", ""))
        if aid and (aid not in best or _int(d.get("liked_count")) > _int(best[aid].get("liked_count"))):
            best[aid] = d
    rows = sorted(best.values(), key=lambda d: _int(d.get("liked_count")), reverse=True)
    items = []
    for d in rows[:limit]:
        text = (d.get("title") or d.get("desc") or "抖音视频").split("#")[0].strip()
        items.append({
            "title": text[:80] or "抖音视频",
            "url": d.get("aweme_url") or f"https://www.douyin.com/video/{d.get('aweme_id', '')}",
            "snippet": f"❤{d.get('liked_count', '?')} 💬{d.get('comment_count', '?')} · @{d.get('nickname', '')}",
        })
    return items


# ================================================================ 注册表
ENGINES: list[dict] = [
    # -- web_search: 快速事实（开放时间/门票/政策），按 weight 降序降级 --
    {"name": "exa",        "role": "web_search", "weight": 30, "enabled": True, "callable": _call_exa},
    {"name": "tavily",     "role": "web_search", "weight": 20, "enabled": True, "callable": _call_tavily},
    # -- travel_notes: 深度攻略（真人体验/踩坑/路线），调用方按 role 取用 --
    {"name": "xiaohongshu", "role": "travel_notes", "weight": 35, "enabled": True, "callable": _call_xiaohongshu},  # ⚠️ 35s 风控节流
    {"name": "bilibili",    "role": "travel_notes", "weight": 32, "enabled": True, "callable": _call_bilibili},   # 全文: bilibili_subtitle_text(bvid)
    {"name": "douyin",      "role": "travel_notes", "weight": 28, "enabled": True, "callable": _call_douyin},     # ⚠️ 慢速(~1min/次,MediaCrawler 拉起浏览器)；登录态已缓存
    {"name": "amap_poi",  "role": "poi_detail",   "weight": 28, "enabled": True, "callable": _call_amap_poi},  # 需 AMAP_KEY
    {"name": "qweather",  "role": "weather",      "weight": 15, "enabled": True, "callable": _call_qweather},  # 需 QWEATHER_KEY + QWEATHER_API_HOST（V4 专属 Host）
    # -- 预留位：接入 = 加条目 + _call_* 函数 --
    # -- 已评估、明确不接（防重复踩坑） --
    # duckduckgo: 2026-09-21 下线，中文旅游查询基本为空；_call_duckduckgo 保留可随时加回
    # searxng: 公共实例（searx.be）禁 JSON API 返回空，仅自建有意义
    # 马蜂窝/大众点评: 强风控且无现成工具；12306: 无稳定公开 API
]


def get_engine_chain(role: str = "web_search") -> list[dict]:
    """按 weight 降序返回启用的指定角色信源"""
    chain = sorted(
        (e for e in ENGINES if e["role"] == role and e["enabled"]),
        key=lambda e: e["weight"], reverse=True,
    )
    return chain


def search_with_chain(query: str, limit: int = 5, role: str = "web_search") -> tuple[list[dict], str]:
    """沿引擎链依次尝试，返回 (结果, 实际使用的引擎名)；全失败返回 ([], "none")"""
    for engine in get_engine_chain(role):
        try:
            items = engine["callable"](query, limit)
            if items:
                return items[:limit], engine["name"]
        except Exception:
            continue  # 静默降级到下一个引擎
    return [], "none"
