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
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REQUEST_TIMEOUT = 12
WEATHER_TIMEOUT = 15  # Open-Meteo geocoding 首次实测约 8s，12s 超时不够稳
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


# ---------------------------------------------------------------- 天气（结构化入口）
# 和风 / Open-Meteo 不再挂 ENGINES：按日期窗口分派，避免 3d 预报对多日请求静默截断。
_WEATHER_GEO_CACHE = Path(__file__).resolve().parents[1] / ".cache" / "weather_geo.json"

_WMO_LABELS = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
    56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "阵雨", 82: "阵雨",
    85: "阵雪", 86: "阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "雷阵雨伴冰雹",
}
_WIND_DIRS = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"]


def _weather_error(city: str, message: str) -> dict:
    return {"ok": False, "source": "none", "city": city, "error": message}


def _weather_get_json(url: str) -> dict:
    """Open-Meteo 本机偶发 SSL EOF/空响应，重试一次再判定失败。"""
    last_error: Exception | None = None
    for _ in range(2):
        try:
            return _http_get_json(url, timeout=WEATHER_TIMEOUT)
        except urllib.error.HTTPError:
            raise  # HTTP 错误（含 429 限流）不重试
        except Exception as exc:
            last_error = exc
    raise last_error or RuntimeError("请求失败")


def _to_int(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _wmo_label(code) -> str:
    code_int = _to_int(code)
    if code_int is None:
        return f"未知({code})"
    return _WMO_LABELS.get(code_int, f"未知({code_int})")


def _wind_label(speed, direction_deg) -> str:
    if speed is None:
        return ""
    try:
        speed_val = float(speed)
    except (TypeError, ValueError):
        return ""
    if direction_deg is None:
        return f"{speed_val:.0f}km/h"
    try:
        deg = float(direction_deg) % 360
        direction = _WIND_DIRS[int((deg + 22.5) // 45) % 8] + "风"
    except (TypeError, ValueError):
        return f"{speed_val:.0f}km/h"
    return f"{direction} {speed_val:.0f}km/h"


def _load_geo_cache() -> dict:
    try:
        with open(_WEATHER_GEO_CACHE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_geo_cache(cache: dict) -> None:
    # 缓存只是省请求的加速层，写失败不能影响本次天气查询
    try:
        _WEATHER_GEO_CACHE.parent.mkdir(parents=True, exist_ok=True)
        with open(_WEATHER_GEO_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _parse_amap_location(location: str) -> tuple[float, float] | None:
    """高德 location 为 "lng,lat"，转成 (lat, lon) 并保留 2 位小数。"""
    try:
        lng_s, lat_s = str(location).split(",", 1)
        return round(float(lat_s), 2), round(float(lng_s), 2)
    except (ValueError, TypeError):
        return None


def _geocode_for_weather(city: str) -> tuple[float, float]:
    """国内优先高德，失败/空坐标才回退 Open-Meteo geocoding；结果缓存到 .cache/weather_geo.json。"""
    cache = _load_geo_cache()
    cached = cache.get(city)
    if isinstance(cached, dict) and cached.get("lat") is not None and cached.get("lon") is not None:
        try:
            return round(float(cached["lat"]), 2), round(float(cached["lon"]), 2)
        except (TypeError, ValueError):
            pass

    lat = lon = None
    provider = None
    reason = ""
    try:
        import amap_client
        result = amap_client.geocode(city)
        if result.ok and isinstance(result.data, dict):
            parsed = _parse_amap_location(result.data.get("location", ""))
            if parsed:
                lat, lon = parsed
                provider = "amap"
            else:
                reason = "高德返回坐标为空"
        elif not result.ok:
            reason = result.error or "高德未找到坐标"
        else:
            reason = "高德返回坐标为空"
    except Exception as exc:
        reason = f"高德异常：{exc}"

    if provider is None:
        try:
            params = {"name": city, "count": 1, "language": "zh"}
            url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(params)
            payload = _weather_get_json(url)
            results = payload.get("results") or []
            if results:
                first = results[0]
                lat = float(first["latitude"])
                lon = float(first["longitude"])
                provider = "open-meteo"
            else:
                extra = "Open-Meteo geocoding 无结果"
                reason = f"{reason}; {extra}" if reason else extra
        except Exception as exc:
            extra = f"Open-Meteo geocoding 异常：{exc}"
            reason = f"{reason}; {extra}" if reason else extra

    if provider is None or lat is None or lon is None:
        raise RuntimeError(f"坐标获取失败：{reason or '无结果'}")

    lat, lon = round(lat, 2), round(lon, 2)
    cache[city] = {"lat": lat, "lon": lon, "provider": provider}
    _save_geo_cache(cache)
    return lat, lon


def _qweather_get(path: str, params: dict, host: str) -> dict:
    url = f"https://{host}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={**UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=WEATHER_TIMEOUT) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            import gzip
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))


def _qweather_check(payload: dict, what: str) -> None:
    code = str(payload.get("code", ""))
    if code and code != "200":
        raise RuntimeError(f"和风{what}返回 code={code}")


def _fetch_qweather(city: str, start: date, days: int) -> dict:
    """和风结构化取数：city lookup → now + 3d；窗口条件由 get_weather 预先保证。"""
    key = os.getenv("QWEATHER_KEY", "")
    host = os.getenv("QWEATHER_API_HOST", "").replace("https://", "").replace("http://", "").strip("/")
    if not key or not host:
        raise RuntimeError("QWEATHER_KEY / QWEATHER_API_HOST 未配置")

    geo = _qweather_get("/geo/v2/city/lookup", {"location": city, "key": key, "number": 1}, host)
    _qweather_check(geo, "城市查询")
    locations = geo.get("location") or []
    if not locations:
        raise RuntimeError(f"和风未找到城市：{city}")
    loc = locations[0]
    country = str(loc.get("country") or "").strip()
    if country and country != "中国":
        # 和风城市库覆盖海外但字段/语言不稳定，统一交给 Open-Meteo（见验收海外城市用例）
        raise RuntimeError(f"仅支持国内城市（{country}），改用 Open-Meteo")
    city_id = loc.get("id")
    if not city_id:
        raise RuntimeError(f"和风城市 ID 为空：{city}")

    now_payload = _qweather_get("/v7/weather/now", {"location": city_id, "key": key}, host)
    _qweather_check(now_payload, "实况")
    daily_payload = _qweather_get("/v7/weather/3d", {"location": city_id, "key": key}, host)
    _qweather_check(daily_payload, "预报")

    now = now_payload.get("now") or {}
    if not now:
        raise RuntimeError("和风实况返回空")
    temp_c = _to_int(now.get("temp"))
    if temp_c is None:
        raise RuntimeError("和风实况温度缺失")
    current = {
        "label": now.get("text", ""),
        "temp_c": temp_c,
        "humidity": _to_int(now.get("humidity")),
        "wind": f"{now.get('windDir', '')} {now.get('windScale', '')}级".strip(),
        "report_time": now_payload.get("updateTime") or now.get("obsTime") or "",
    }

    start_iso = start.isoformat()
    end_iso = (start + timedelta(days=days - 1)).isoformat()
    selected = [
        item for item in (daily_payload.get("daily") or [])
        if start_iso <= str(item.get("fxDate") or "") <= end_iso
    ]
    selected.sort(key=lambda item: str(item.get("fxDate") or ""))
    if len(selected) < days:
        raise RuntimeError(f"和风 3d 预报不足 {days} 天（实际 {len(selected)} 天）")
    selected = selected[:days]

    days_out = []
    for item in selected:
        low = _to_int(item.get("tempMin"))
        high = _to_int(item.get("tempMax"))
        if low is None or high is None:
            raise RuntimeError("和风预报温度缺失")
        days_out.append({
            "date": str(item.get("fxDate")),
            "label": item.get("textDay", ""),
            "low": low,
            "high": high,
            "precip_prob": None,
            "wind": f"{item.get('windDirDay', '')} {item.get('windScaleDay', '')}级".strip(),
            "source": "qweather",
        })

    return {
        "ok": True,
        "city": city,
        "source": "qweather",
        "current": current,
        "days": days_out,
        "attribution": "数据来源：和风天气 QWeather",
        "truncated": False,
        "warnings": [],
    }


def _fetch_open_meteo(city: str, start: date, days: int, warnings: list[str]) -> dict:
    today = date.today()
    # Open-Meteo 的「最远可报日」按 UTC 当天 +15 算：UTC+8 的 0–8 点本地日期比 UTC 早一天，
    # 按本地 today+15 截断会让边界日期被 API 400（实测 2026-12-18 00:55 请求 2027-01-02 被拒）
    max_date = min(today, datetime.now(timezone.utc).date()) + timedelta(days=15)
    if start > max_date:
        return _weather_error(city, f"起始日期超出预报范围，最远可报日期为 {max_date.isoformat()}")

    warnings = list(warnings)
    truncated = False
    if start < today:
        warnings.append("起始日期早于今天，已从今天起报")
        start = today

    end = start + timedelta(days=days - 1)
    if end > max_date:
        requested_end = end
        end = max_date
        truncated = True
        warnings.append(
            f"请求区间 {start.isoformat()}~{requested_end.isoformat()} 超出最远可报日期 "
            f"{max_date.isoformat()}，实际区间 {start.isoformat()}~{end.isoformat()}"
        )
    count = (end - start).days + 1

    try:
        lat, lon = _geocode_for_weather(city)
    except Exception as exc:
        return _weather_error(city, str(exc))

    params = {
        "latitude": lat,
        "longitude": lon,
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,wind_speed_10m_max,wind_direction_10m_dominant"
        ),
        "timezone": "auto",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    try:
        payload = _weather_get_json(url)
    except Exception as exc:
        return _weather_error(city, f"Open-Meteo 请求失败：{exc}")

    daily = payload.get("daily") or {}
    times = daily.get("time") or []
    if not times:
        return _weather_error(city, "Open-Meteo 返回预报为空")

    def _at(seq, idx):
        return seq[idx] if idx < len(seq) else None

    items = []
    for idx, day_str in enumerate(times):
        day_text = str(day_str)[:10]
        if not (start.isoformat() <= day_text <= end.isoformat()):
            continue
        low = _to_int(_at(daily.get("temperature_2m_min") or [], idx))
        high = _to_int(_at(daily.get("temperature_2m_max") or [], idx))
        if low is None or high is None:
            return _weather_error(city, "Open-Meteo 温度字段缺失")
        precip = _to_int(_at(daily.get("precipitation_probability_max") or [], idx))
        if precip is not None:
            precip = max(0, min(100, precip))
        items.append({
            "date": day_text,
            "label": _wmo_label(_at(daily.get("weather_code") or [], idx)),
            "low": low,
            "high": high,
            "precip_prob": precip,
            "wind": _wind_label(
                _at(daily.get("wind_speed_10m_max") or [], idx),
                _at(daily.get("wind_direction_10m_dominant") or [], idx),
            ),
            "source": "open-meteo",
        })
    items.sort(key=lambda item: item["date"])
    if len(items) != count:
        return _weather_error(city, f"Open-Meteo 返回天数不符：期望 {count} 天，实际 {len(items)} 天")

    return {
        "ok": True,
        "city": city,
        "source": "open-meteo",
        "current": None,
        "days": items,
        "attribution": "Weather data by Open-Meteo.com (CC BY 4.0)",
        "truncated": truncated,
        "warnings": warnings,
    }


def get_weather(city: str, start_date: str | None = None, days: int = 3) -> dict:
    """结构化天气入口：按窗口分派和风/Open-Meteo；和风失败自动降级并在 warnings 留原因。"""
    if city is None or not str(city).strip():
        return _weather_error(city, "缺少城市")
    city = str(city).strip()

    try:
        days = int(days)
    except (TypeError, ValueError):
        return _weather_error(city, f"days 不合法：{days!r}")
    if days < 1:
        return _weather_error(city, "days 必须为正整数")

    today = date.today()
    if start_date is None or start_date == "":
        start = today
    else:
        start_text = str(start_date)
        try:
            if len(start_text) != 10:
                raise ValueError
            start = datetime.strptime(start_text, "%Y-%m-%d").date()
        except ValueError:
            return _weather_error(city, f"start_date 格式应为 YYYY-MM-DD：{start_date!r}")

    horizon_end = today + timedelta(days=2)
    qweather_ok = (
        days <= 3
        and today <= start <= horizon_end
        and start + timedelta(days=days - 1) <= horizon_end
    )
    fallback_warnings: list[str] = []
    if qweather_ok:
        try:
            return _fetch_qweather(city, start, days)
        except Exception as exc:
            fallback_warnings.append(f"和风不可用：{exc}")
    return _fetch_open_meteo(city, start, days, fallback_warnings)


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
    # 天气查询不走 ENGINES（和风/Open-Meteo 按日期窗口结构化分派），见 get_weather(city, start_date, days)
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
