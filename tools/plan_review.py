#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""行程时间账校验（高德实算版）。

读取扩展后的 trip.json，用高德 geocode + plan_route 实算每段交通，校验每日时间账与日期覆盖，
输出逐日时间账报告；作为多日行程交付前的硬闸门。
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import date
from pathlib import Path
from typing import NamedTuple

_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

# config.py 在 import 时读取 AMAP_KEY；普通 shell 没有该 env，必须先加载 ~/.hermes/.env，
# 再 import amap_client（它会 import config）。
from sources_registry import _load_env_fallback  # noqa: E402

_load_env_fallback()

import amap_client  # noqa: E402

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
LOC_RE = re.compile(r"^-?\d+(\.\d+)?,-?\d+(\.\d+)?$")
# 泛称只认归一化后的整串；子串匹配会误杀「如家酒店」「虹桥火车站」等具体名称。
GENERIC_NODE_RE = re.compile(
    r"^(酒店|宾馆|民宿|客栈|住处|车站|火车站|机场|码头)(附近|周边)?$"
)
ALLOWED_MODES = {"walking", "transit", "driving"}
ALLOWED_TOP_KEYS = {"title", "items", "spatial_notes", "days"}
ALLOWED_DAY_KEYS = {
    "date", "city", "window", "start", "end", "fixed", "stops",
    "meal_rest_minutes", "buffer_minutes",
}
ALLOWED_START_KEYS = {"name", "city", "loc"}
ALLOWED_END_KEYS = {"name", "city", "mode", "loc"}
ALLOWED_STOP_KEYS = {"name", "city", "visit_minutes", "basis", "mode", "loc"}
ALLOWED_FIXED_KEYS = {"label", "start", "end"}
ALLOWED_ITEM_KEYS = {"name", "city", "visit_date"}
SUMMARY_DAY_KEYS = (
    "date", "available_minutes", "travel_minutes", "visit_minutes",
    "meal_rest_minutes", "buffer_minutes", "slack_minutes",
    "unverified_segments", "verdict",
)
STATUS_EXIT = {"pass": 0, "fail": 1, "error": 2, "incomplete": 3}


class _GeoResolution(NamedTuple):
    location: str | None
    reason: str | None
    source: str | None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_date_str(value) -> bool:
    if not isinstance(value, str) or not DATE_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _parse_time_str(value) -> int | None:
    if not isinstance(value, str) or not TIME_RE.match(value):
        return None
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def _valid_loc_str(value) -> bool:
    return isinstance(value, str) and LOC_RE.match(value) is not None


def _validate_loc(raw_loc, path: str, errors: list[str]) -> str | None:
    if raw_loc is None or _valid_loc_str(raw_loc):
        return raw_loc
    # loc 只收 GCJ-02（高德坐标）的 "lng,lat"；WGS-84 会在国内底图上偏几百米。
    errors.append(f"{path}.loc 必须是 GCJ-02 坐标 \"lng,lat\"：{raw_loc!r}")
    return None


def _validate_node(raw, path: str, errors: list[str], *, allow_mode: bool):
    if raw is None:
        return None
    if isinstance(raw, str):
        name = raw.strip()
        if not name:
            errors.append(f"{path} 不能为空字符串")
            return None
        return {"name": name, "city": None, "mode": None, "loc": None}
    if not isinstance(raw, dict):
        errors.append(f"{path} 必须是字符串或对象")
        return None
    allowed_keys = ALLOWED_END_KEYS if allow_mode else ALLOWED_START_KEYS
    unknown = set(raw) - allowed_keys
    if unknown:
        errors.append(f"{path} 含未知键：{', '.join(sorted(unknown))}")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append(f"{path}.name 必填且非空")
        name = ""
    city = raw.get("city")
    if city is not None and (not isinstance(city, str) or not city.strip()):
        errors.append(f"{path}.city 必须是非空字符串")
        city = None
    mode = raw.get("mode") if allow_mode else None
    if mode is not None and (not isinstance(mode, str) or mode not in ALLOWED_MODES):
        errors.append(f"{path}.mode 不合法：{mode!r}")
        mode = None
    loc = _validate_loc(raw.get("loc"), path, errors)
    return {
        "name": name.strip(),
        "city": city.strip() if city else None,
        "mode": mode,
        "loc": loc,
    }


def _validate_trip(trip) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    if not isinstance(trip, dict):
        return None, ["trip.json 顶层必须是 JSON 对象"]

    unknown_top = set(trip) - ALLOWED_TOP_KEYS
    if unknown_top:
        errors.append(f"顶层含未知键：{', '.join(sorted(unknown_top))}")

    title = trip.get("title", "")
    if title is None:
        title = ""
    if not isinstance(title, str):
        errors.append("title 必须是字符串")
        title = ""

    spatial_notes = trip.get("spatial_notes")
    if not isinstance(spatial_notes, str) or not spatial_notes.strip():
        errors.append("spatial_notes 必填且非空")

    items_raw = trip.get("items", [])
    items = []
    if not isinstance(items_raw, list):
        errors.append("items 必须是数组")
        items_raw = []
    for idx, item in enumerate(items_raw):
        path = f"items[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path} 必须是对象")
            continue
        unknown = set(item) - ALLOWED_ITEM_KEYS
        if unknown:
            errors.append(f"{path} 含未知键：{', '.join(sorted(unknown))}")
        name = item.get("name")
        city = item.get("city")
        visit_date = item.get("visit_date")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{path}.name 必填且非空")
        if not isinstance(city, str) or not city.strip():
            errors.append(f"{path}.city 必填且非空")
        if not _valid_date_str(visit_date):
            errors.append(f"{path}.visit_date 必须是 YYYY-MM-DD：{visit_date!r}")
        items.append({
            "name": name.strip() if isinstance(name, str) else "",
            "city": city.strip() if isinstance(city, str) else "",
            "visit_date": visit_date if isinstance(visit_date, str) else "",
        })

    days_raw = trip.get("days")
    days = []
    seen_dates: set[str] = set()
    if not isinstance(days_raw, list) or not days_raw:
        errors.append("days 必填且为非空数组")
        days_raw = []

    for idx, day in enumerate(days_raw):
        path = f"days[{idx}]"
        if not isinstance(day, dict):
            errors.append(f"{path} 必须是对象")
            continue
        unknown = set(day) - ALLOWED_DAY_KEYS
        if unknown:
            errors.append(f"{path} 含未知键：{', '.join(sorted(unknown))}")

        day_date = day.get("date")
        if not _valid_date_str(day_date):
            errors.append(f"{path}.date 必须是 YYYY-MM-DD：{day_date!r}")
        elif day_date in seen_dates:
            errors.append(f"{path}.date 重复：{day_date}")
        else:
            seen_dates.add(day_date)

        city = day.get("city")
        if not isinstance(city, str) or not city.strip():
            errors.append(f"{path}.city 必填且非空")
            city = ""
        city = city.strip()

        window_min: tuple[int, int] | None = None
        window = day.get("window")
        if not isinstance(window, list) or len(window) != 2:
            errors.append(f"{path}.window 必须是 [\"HH:MM\", \"HH:MM\"]")
        else:
            win_start = _parse_time_str(window[0])
            win_end = _parse_time_str(window[1])
            if win_start is None or win_end is None:
                errors.append(f"{path}.window 时间格式必须是 HH:MM：{window!r}")
            elif win_start >= win_end:
                errors.append(f"{path}.window 倒置或时长非正：{window!r}")
            else:
                window_min = (win_start, win_end)

        start = _validate_node(day.get("start"), f"{path}.start", errors, allow_mode=False)
        end = _validate_node(day.get("end"), f"{path}.end", errors, allow_mode=True)

        stops_raw = day.get("stops")
        stops = []
        if not isinstance(stops_raw, list):
            errors.append(f"{path}.stops 必须是数组")
            stops_raw = []
        for sidx, stop in enumerate(stops_raw):
            spath = f"{path}.stops[{sidx}]"
            if not isinstance(stop, dict):
                errors.append(f"{spath} 必须是对象")
                continue
            unknown_stop = set(stop) - ALLOWED_STOP_KEYS
            if unknown_stop:
                errors.append(f"{spath} 含未知键：{', '.join(sorted(unknown_stop))}")
            name = stop.get("name")
            if not isinstance(name, str) or not name.strip():
                errors.append(f"{spath}.name 必填且非空")
                name = ""
            visit_minutes = stop.get("visit_minutes")
            if not _is_int(visit_minutes) or visit_minutes < 0:
                errors.append(f"{spath}.visit_minutes 必须是 ≥0 的整数")
                visit_minutes = 0
            basis = stop.get("basis")
            if not isinstance(basis, str) or not basis.strip():
                errors.append(f"{spath}.basis 必填且非空")
            stop_city = stop.get("city")
            if stop_city is not None and (not isinstance(stop_city, str) or not stop_city.strip()):
                errors.append(f"{spath}.city 必须是非空字符串")
                stop_city = None
            stop_mode = stop.get("mode")
            if stop_mode is not None and (
                not isinstance(stop_mode, str) or stop_mode not in ALLOWED_MODES
            ):
                errors.append(f"{spath}.mode 不合法：{stop_mode!r}")
                stop_mode = None
            stop_loc = _validate_loc(stop.get("loc"), spath, errors)
            stops.append({
                "name": name.strip(),
                "city": stop_city.strip() if stop_city else None,
                "visit_minutes": visit_minutes,
                "basis": basis.strip() if isinstance(basis, str) else "",
                "mode": stop_mode,
                "loc": stop_loc,
            })

        fixed_raw = day.get("fixed", [])
        fixed = []
        fixed_intervals: list[tuple[int, int]] = []
        if not isinstance(fixed_raw, list):
            errors.append(f"{path}.fixed 必须是数组")
            fixed_raw = []
        for fidx, fx in enumerate(fixed_raw):
            fpath = f"{path}.fixed[{fidx}]"
            if not isinstance(fx, dict):
                errors.append(f"{fpath} 必须是对象")
                continue
            unknown_fx = set(fx) - ALLOWED_FIXED_KEYS
            if unknown_fx:
                errors.append(f"{fpath} 含未知键：{', '.join(sorted(unknown_fx))}")
            label = fx.get("label")
            if not isinstance(label, str) or not label.strip():
                errors.append(f"{fpath}.label 必填且非空")
                label = ""
            f_start = _parse_time_str(fx.get("start"))
            f_end = _parse_time_str(fx.get("end"))
            if f_start is None or f_end is None:
                errors.append(f"{fpath} start/end 时间格式必须是 HH:MM")
                continue
            if f_start >= f_end:
                errors.append(f"{fpath} 区间无效（start >= end）：{fx.get('start')}–{fx.get('end')}")
                continue
            if window_min is not None and (f_start < window_min[0] or f_end > window_min[1]):
                errors.append(f"{fpath} 越界：{fx.get('start')}–{fx.get('end')} 不在 window 内")
            fixed_intervals.append((f_start, f_end))
            fixed.append({
                "label": label.strip(),
                "start": fx.get("start"),
                "end": fx.get("end"),
                "start_min": f_start,
                "end_min": f_end,
            })

        fixed_intervals.sort()
        for i in range(1, len(fixed_intervals)):
            if fixed_intervals[i][0] < fixed_intervals[i - 1][1]:
                errors.append(f"{path}.fixed 区间重叠：{fixed_intervals[i - 1]} 与 {fixed_intervals[i]}")

        meal_rest = day.get("meal_rest_minutes", 0)
        if not _is_int(meal_rest) or meal_rest < 0:
            errors.append(f"{path}.meal_rest_minutes 必须是 ≥0 的整数")
            meal_rest = 0
        buffer_minutes = day.get("buffer_minutes", 0)
        if not _is_int(buffer_minutes) or buffer_minutes < 0:
            errors.append(f"{path}.buffer_minutes 必须是 ≥0 的整数")
            buffer_minutes = 0

        available = 0
        if window_min is not None:
            fixed_total = sum(end_m - start_m for start_m, end_m in fixed_intervals)
            available = (window_min[1] - window_min[0]) - fixed_total
            if available < 1:
                errors.append(f"{path} available_minutes 必须 ≥1（当前 {available}）")

        days.append({
            "date": day_date if isinstance(day_date, str) else "",
            "city": city,
            "window": window if isinstance(window, list) else [],
            "window_min": window_min,
            "start": start,
            "end": end,
            "fixed": fixed,
            "stops": stops,
            "meal_rest_minutes": meal_rest,
            "buffer_minutes": buffer_minutes,
            "available_minutes": available,
        })

    if errors:
        return None, errors
    return {
        "title": title,
        "items": items,
        "spatial_notes": spatial_notes,
        "days": days,
    }, []


def _parse_location(location) -> tuple[float, float] | None:
    """解析高德 location ("lng,lat") → (lon, lat)。"""
    if not isinstance(location, str):
        return None
    try:
        lng_s, lat_s = location.split(",", 1)
        return float(lng_s), float(lat_s)
    except (ValueError, TypeError):
        return None


def _haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """两坐标 (lon, lat) 的直线距离，仅用于缺省方式判定（绝不当用时）。"""
    lon1, lat1 = a
    lon2, lat2 = b
    radius = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    h = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(h)))


def _default_geocode(name: str, city: str) -> str | None:
    try:
        result = amap_client.geocode(name, city)
    except Exception:
        return None
    if not getattr(result, "ok", False):
        return None
    data = getattr(result, "data", None)
    if isinstance(data, dict):
        location = data.get("location")
        if isinstance(location, str) and location.strip():
            return location
    return None


def _default_route(origin_loc: str, dest_loc: str, city: str, mode: str) -> dict:
    try:
        result = amap_client.plan_route(origin_loc, dest_loc, city or "", mode)
    except Exception as exc:
        return {"ok": False, "duration_s": 0, "distance_m": None, "error": str(exc)}
    if not getattr(result, "ok", False):
        return {
            "ok": False,
            "duration_s": 0,
            "distance_m": None,
            "error": getattr(result, "error", None),
        }
    data = getattr(result, "data", None)
    duration_s = getattr(data, "duration_s", None) if data is not None else None
    distance_m = getattr(data, "distance_m", None) if data is not None else None
    return {"ok": True, "duration_s": duration_s, "distance_m": distance_m, "error": None}


def _resolve_node_city(node: dict, day_city: str) -> str:
    city = node.get("city")
    return city if city else day_city


def _is_generic_name(name: str) -> bool:
    """仅整串精确匹配泛称，绝不做子串匹配；「如家酒店」「虹桥火车站」属具体名称。"""
    if not isinstance(name, str):
        return False
    normalized = re.sub(r"[\s\u3000]+", "", name)
    return bool(normalized) and GENERIC_NODE_RE.fullmatch(normalized) is not None


def _default_search_poi(name: str, city: str):
    try:
        result = amap_client.search_poi(name, city)
    except Exception:
        return None
    if not getattr(result, "ok", False):
        return None
    data = getattr(result, "data", None)
    if not isinstance(data, list):
        return None
    return [
        {
            "name": item.get("name") if isinstance(item, dict) else getattr(item, "name", None),
            "location": (
                item.get("location") if isinstance(item, dict) else getattr(item, "location", None)
            ),
        }
        for item in data
    ]


def _top_poi(result) -> tuple[str, str] | None:
    if not isinstance(result, list) or not result:
        return None
    top = result[0]
    if not isinstance(top, dict):
        return None
    poi_name, location = top.get("name"), top.get("location")
    if not isinstance(poi_name, str) or not isinstance(location, str):
        return None
    poi_name, location = poi_name.strip(), location.strip()
    if not poi_name or _parse_location(location) is None:
        return None
    return poi_name, location


def _poi_matches_query(query: str, poi_name: str) -> bool:
    query = query.strip()
    poi_name = poi_name.strip()
    if not query or not poi_name:
        return False
    if len(query) >= 2 and query in poi_name:
        return True
    return poi_name in query


def review_trip(trip, *, geocode_fn=None, route_fn=None, search_fn=None) -> dict:
    """校验行程时间账；默认调用高德，单测可注入 geocode_fn / route_fn / search_fn 避免联网。"""
    normalized, schema_errors = _validate_trip(trip)
    if schema_errors:
        title = ""
        if isinstance(trip, dict) and isinstance(trip.get("title"), str):
            title = trip["title"]
        return {
            "status": "error",
            "exit": STATUS_EXIT["error"],
            "title": title,
            "days": [],
            "warnings": [],
            "errors": schema_errors,
        }

    geocode = geocode_fn or _default_geocode
    route = route_fn or _default_route
    search_poi = search_fn or _default_search_poi
    title = normalized["title"]
    warnings: list[str] = []
    errors: list[str] = []
    day_results: list[dict] = []

    day_dates = {day["date"] for day in normalized["days"]}
    for item in normalized["items"]:
        if item["visit_date"] not in day_dates:
            errors.append(
                f"日期未覆盖：{item['visit_date']}（{item['name']} 的 visit_date 未出现在 days 中）"
            )

    geo_cache: dict[tuple[str, str], _GeoResolution] = {}

    def resolve_geo(name: str, city: str) -> _GeoResolution:
        key = (name, city)
        if key in geo_cache:
            return geo_cache[key]
        try:
            location = geocode(name, city)
        except Exception as exc:
            location, reason = None, f"geocode 异常：{exc}"
        else:
            if not location:
                location, reason = None, "geocode 无结果"
            elif _parse_location(location) is None:
                location, reason = None, f"坐标格式无效：{location!r}"
            else:
                reason = None
        if location is not None:
            geo_cache[key] = _GeoResolution(location, None, "amap")
            return geo_cache[key]
        # 泛称禁止 POI 回退：随便抓一个酒店当起点比 unverified 更糟。
        if not _is_generic_name(name):
            poi_result = None
            poi_reason = "POI 未命中"
            try:
                poi_result = search_poi(name, city)
            except Exception as exc:
                poi_reason = f"POI 搜索异常：{exc}"
            top = _top_poi(poi_result)
            if top is not None and _poi_matches_query(name, top[0]):
                geo_cache[key] = _GeoResolution(top[1], None, "amap_poi")
                return geo_cache[key]
            reason = f"{reason}；{poi_reason}"
        geo_cache[key] = _GeoResolution(None, reason, None)
        return geo_cache[key]

    for day in normalized["days"]:
        day_date = day["date"]
        day_city = day["city"]
        nodes: list[dict] = []
        if day["start"] is not None:
            nodes.append({
                "kind": "start",
                "label": "start",
                "name": day["start"]["name"],
                "city": _resolve_node_city(day["start"], day_city),
                "mode": None,
                "loc": day["start"].get("loc"),
            })
        for sidx, stop in enumerate(day["stops"]):
            nodes.append({
                "kind": "stop",
                "label": f"stops[{sidx}]",
                "name": stop["name"],
                "city": _resolve_node_city(stop, day_city),
                "mode": stop.get("mode"),
                "loc": stop.get("loc"),
            })
        if day["end"] is not None:
            nodes.append({
                "kind": "end",
                "label": "end",
                "name": day["end"]["name"],
                "city": _resolve_node_city(day["end"], day_city),
                "mode": day["end"].get("mode"),
                "loc": day["end"].get("loc"),
            })

        for node in nodes:
            if not node.get("loc") and _is_generic_name(node["name"]):
                warnings.append(
                    f"{day_date} {node['label']}「{node['name']}」"
                    "疑似泛称名称，请改具体店名/站名或补 loc"
                )

        segments: list[dict] = []
        travel_minutes = 0
        unverified_segments = 0

        for node in nodes:
            if node.get("loc"):
                resolution = _GeoResolution(node["loc"], None, "coord")
            else:
                resolution = resolve_geo(node["name"], node["city"])
            node["location"] = resolution.location
            node["geo_error"] = resolution.reason
            node["resolved_source"] = resolution.source

        for idx in range(len(nodes) - 1):
            origin = nodes[idx]
            dest = nodes[idx + 1]
            author_mode = dest.get("mode")
            origin_loc = origin.get("location")
            dest_loc = dest.get("location")
            origin_xy = _parse_location(origin_loc)
            dest_xy = _parse_location(dest_loc)
            straight_m = (
                _haversine_m(origin_xy, dest_xy) if origin_xy and dest_xy else None
            )
            mode = author_mode
            if mode is None and straight_m is not None:
                mode = "walking" if straight_m < 1500 else "transit"

            base_segment = {
                "date": day_date,
                "from": origin["name"],
                "to": dest["name"],
                "mode": mode or "unknown",
                "distance_m": None,
                "duration_s": None,
                "minutes": None,
                "source": "unverified",
                "reason": None,
            }

            if origin_loc is None or dest_loc is None:
                reasons = []
                if origin_loc is None:
                    reasons.append(f"{origin['name']} {origin.get('geo_error') or '坐标缺失'}")
                if dest_loc is None:
                    reasons.append(f"{dest['name']} {dest.get('geo_error') or '坐标缺失'}")
                base_segment["reason"] = "；".join(reasons)
                segments.append(base_segment)
                unverified_segments += 1
                continue

            origin_city = origin.get("city") or day_city
            if mode == "transit" and not origin_city:
                base_segment["reason"] = "transit 缺起点城市"
                segments.append(base_segment)
                unverified_segments += 1
                continue

            if mode not in ALLOWED_MODES:
                base_segment["reason"] = f"不支持的交通方式：{mode!r}"
                segments.append(base_segment)
                unverified_segments += 1
                continue

            try:
                route_result = route(origin_loc, dest_loc, origin_city or "", mode)
            except Exception as exc:
                route_result = {"ok": False, "duration_s": None, "distance_m": None, "error": str(exc)}

            if not isinstance(route_result, dict) or not route_result.get("ok"):
                err = (
                    route_result.get("error") if isinstance(route_result, dict) else None
                ) or "route 返回失败"
                base_segment["reason"] = str(err)
                segments.append(base_segment)
                unverified_segments += 1
                continue

            duration_s = route_result.get("duration_s")
            if (
                isinstance(duration_s, bool)
                or not isinstance(duration_s, (int, float))
                or duration_s <= 0
            ):
                base_segment["reason"] = "route 无有效时长"
                segments.append(base_segment)
                unverified_segments += 1
                continue

            minutes = int(math.ceil(duration_s / 60.0))
            distance_m = route_result.get("distance_m")
            if isinstance(distance_m, bool) or not isinstance(distance_m, (int, float)):
                distance_m = None
            resolved = {origin.get("resolved_source"), dest.get("resolved_source")}
            if "coord" in resolved:
                verified_source = "coord"
            elif "amap_poi" in resolved:
                verified_source = "amap_poi"
            else:
                verified_source = "amap"
            base_segment.update({
                "mode": mode,
                "distance_m": int(distance_m) if distance_m is not None else None,
                "duration_s": int(duration_s),
                "minutes": minutes,
                "source": verified_source,
                "reason": None,
            })
            segments.append(base_segment)
            travel_minutes += minutes

        visit_minutes = sum(stop["visit_minutes"] for stop in day["stops"])
        meal_rest = day["meal_rest_minutes"]
        buffer_minutes = day["buffer_minutes"]
        available = day["available_minutes"]
        total_known = travel_minutes + visit_minutes + meal_rest + buffer_minutes
        slack = available - total_known

        day_failed = False
        day_incomplete = False

        if not day["stops"]:
            errors.append(f"{day_date} 当天无 stops")
            day_failed = True

        missing_ends = []
        if day["start"] is None:
            missing_ends.append("start")
        if day["end"] is None:
            missing_ends.append("end")
        if missing_ends:
            warnings.append(f"{day_date} 缺少 {'/'.join(missing_ends)}，首末段未纳入")
            day_incomplete = True

        if total_known > available:
            over = total_known - available
            errors.append(
                f"{day_date} 时间账超出 {over} 分钟（total={total_known}, available={available}）"
            )
            day_failed = True

        if unverified_segments > 0:
            if slack >= 30:
                warnings.append(
                    f"{day_date} 有 {unverified_segments} 处未验证段，余量 {slack} 分钟 ≥ 30 分钟，已告警放行"
                )
            else:
                errors.append(
                    f"{day_date} 未验证段 {unverified_segments} 处且余量 {slack} 分钟 < 30 分钟"
                )
                day_failed = True

        if day_failed:
            verdict = "fail"
        elif day_incomplete:
            verdict = "incomplete"
        elif unverified_segments > 0 and slack >= 30:
            verdict = "pass_with_warnings"
        else:
            verdict = "pass"

        day_results.append({
            "date": day_date,
            "window": day["window"],
            "available_minutes": available,
            "travel_minutes": travel_minutes,
            "visit_minutes": visit_minutes,
            "meal_rest_minutes": meal_rest,
            "buffer_minutes": buffer_minutes,
            "slack_minutes": slack,
            "unverified_segments": unverified_segments,
            "verdict": verdict,
            "segments": segments,
        })

    if errors:
        status = "fail"
    elif any(day["verdict"] == "incomplete" for day in day_results):
        status = "incomplete"
    else:
        status = "pass"

    return {
        "status": status,
        "exit": STATUS_EXIT[status],
        "title": title,
        "days": day_results,
        "warnings": warnings,
        "errors": errors,
    }


def summary_json(result: dict) -> str:
    days = [
        {key: day.get(key) for key in SUMMARY_DAY_KEYS}
        for day in result.get("days", [])
    ]
    payload = {
        "status": result.get("status"),
        "exit": result.get("exit"),
        "days": days,
        "warnings": result.get("warnings", []),
        "errors": result.get("errors", []),
    }
    return json.dumps(payload, ensure_ascii=False)


def _fmt_distance(distance_m) -> str:
    if distance_m is None or distance_m <= 0:
        return "—"
    if distance_m >= 1000:
        return f"{distance_m / 1000:.1f}km"
    return f"{int(distance_m)}m"


def render_markdown(result: dict) -> str:
    title = result.get("title") or "未命名行程"
    lines = [
        f"# ⏱ 行程时间账校验 — {title}",
        "",
        "## 结论",
        f"- 状态：{result.get('status')}（exit {result.get('exit')}）",
        "",
        "## 逐日时间账",
        "| 日期 | 窗口 | 可用 | 交通(实算) | 游览 | 餐休 | 缓冲 | 余量 | 判定 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for day in result.get("days", []):
        window = day.get("window") or ["", ""]
        window_text = f"{window[0]}–{window[1]}" if len(window) == 2 else ""
        lines.append(
            "| {date} | {window} | {available} | {travel} | {visit} | {meal} | {buffer} | {slack} | {verdict} |".format(
                date=day.get("date", ""),
                window=window_text,
                available=day.get("available_minutes", 0),
                travel=day.get("travel_minutes", 0),
                visit=day.get("visit_minutes", 0),
                meal=day.get("meal_rest_minutes", 0),
                buffer=day.get("buffer_minutes", 0),
                slack=day.get("slack_minutes", 0),
                verdict=day.get("verdict", ""),
            )
        )

    lines.extend([
        "",
        "## 分段明细",
        "| 日期 | 段 | 方式 | 距离 | 用时 | 来源 |",
        "| --- | --- | --- | --- | --- | --- |",
    ])
    unverified_reasons: list[str] = []
    for day in result.get("days", []):
        for seg in day.get("segments", []):
            minutes = seg.get("minutes")
            minutes_text = f"{minutes} 分钟" if minutes is not None else "—"
            lines.append(
                "| {date} | {from_} → {to} | {mode} | {dist} | {duration} | {source} |".format(
                    date=seg.get("date", ""),
                    from_=seg.get("from", ""),
                    to=seg.get("to", ""),
                    mode=seg.get("mode", ""),
                    dist=_fmt_distance(seg.get("distance_m")),
                    duration=minutes_text,
                    source=seg.get("source", ""),
                )
            )
            if seg.get("source") == "unverified" and seg.get("reason"):
                unverified_reasons.append(
                    f"- {seg.get('date', '')} {seg.get('from', '')} → {seg.get('to', '')}：{seg.get('reason')}"
                )

    if unverified_reasons:
        lines.extend(["", "### 未验证段原因"])
        lines.extend(unverified_reasons)

    lines.extend(["", "## 告警"])
    warnings = result.get("warnings", [])
    if warnings:
        lines.extend(f"- {warning}" for warning in warnings)
    else:
        lines.append("- 无")

    lines.extend(["", "## 错误"])
    errors = result.get("errors", [])
    if errors:
        lines.extend(f"- {error}" for error in errors)
    else:
        lines.append("- 无")

    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="行程时间账校验（高德实算版）")
    parser.add_argument("trip", help="trip.json 路径")
    parser.add_argument("-o", "--output", help="报告前缀（写出 <prefix>.md）")
    args = parser.parse_args(argv)

    try:
        with open(args.trip, "r", encoding="utf-8") as f:
            trip = json.load(f)
    except Exception as exc:
        result = {
            "status": "error",
            "exit": STATUS_EXIT["error"],
            "title": "",
            "days": [],
            "warnings": [],
            "errors": [f"读取或解析 JSON 失败：{exc}"],
        }
    else:
        result = review_trip(trip)

    print(summary_json(result))
    if args.output:
        prefix = args.output
        out_path = prefix if prefix.endswith(".md") else f"{prefix}.md"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(render_markdown(result))
    return int(result["exit"])


if __name__ == "__main__":
    sys.exit(main())
