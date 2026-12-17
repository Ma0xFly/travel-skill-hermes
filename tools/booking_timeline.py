#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
booking_timeline.py — 行前票务时间线（购票前置规划）

解决痛点：国内热门景点/博物馆多为「提前 N 天 X 点放票 + 实名预约」制，
不提前排清抢票时间点，行程第二天就可能因无票报废。

用法:
    python3 booking_timeline.py trip.json -o booking_out
trip.json 格式:
    {
      "title": "北京三日游",
      "items": [
        {"name": "故宫博物院", "city": "北京", "visit_date": "2026-10-03", "channel_hint": "官网"}
      ]
    }

输出:
    booking_out.md   购票行动表（按抢票时间排序，带规则来源链接）
    booking_out.ics  日历提醒文件（导入手机日历，放票前 30 分钟提醒）

规则提取为启发式（正则会漏），所有条目保留来源链接与原文片段，
不确定的显式标注「需人工确认」——宁可标注也不编造。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sources_registry import search_with_chain  # noqa: E402

# ------------------------------------------------------------------ 规则提取
RE_DAYS_BEFORE = re.compile(r"(?:提前|前)(\d{1,2})\s*[天日]")
RE_CLOCK = re.compile(r"(\d{1,2})\s*[时点:：]\s*(\d{1,2})?\s*分?")
RE_PERIOD_CLOCK = re.compile(r"(上午|下午|晚上|中午|凌晨)?\s*(\d{1,2})\s*[时点:：]\s*(\d{1,2})?\s*分?")
RE_CLOSED = re.compile(r"周([一二三四五六日天])\s*闭馆")
RE_NO_BOOKING = re.compile(r"无需预约|不需要预约|免预约|不用预约|无需预订")
RE_NEED_BOOKING = re.compile(r"需(?:要)?(?:提前)?预约|预约[制参观]|实名预约|抢票")
RE_CHANNEL = re.compile(r"(?:官方)?(公众号|小程序|官网|APP|App|美团|携程|飞猪|去哪儿|抖音)")
CLOCK_KEYWORDS = ("放票", "开售", "开抢", "发售", "放号", "开放预约", "开始预约")


def _clock_from_segment(seg: str) -> str | None:
    """从一小段文本提取时钟（支持 20:00 / 晚8点 / 下午17时30分）。"""
    for m in RE_PERIOD_CLOCK.finditer(seg):
        period, hh, mm = m.group(1), int(m.group(2)), m.group(3)
        if period in ("下午", "晚上") and hh < 12:
            hh += 12
        if period == "中午" and hh < 12:
            hh += 12
        if 6 <= hh <= 23:  # 放票时段合理范围
            return f"{hh:02d}:{int(mm) if mm else 0:02d}"
    return None


def _extract_clock(text: str) -> str | None:
    """只采信放票关键词紧邻的时钟（前 14 字符内、后 6 字符内）；
    找不到就返回 None —— 宁可给日期不给假时刻。"""
    for kw in CLOCK_KEYWORDS:
        for m in re.finditer(kw, text):
            t = _clock_from_segment(text[max(0, m.start() - 14): m.end() + 6])
            if t:
                return t
    return None


def parse_release_rule(text: str) -> dict:
    """从一段中文政策文本抽取放票规则（启发式）。"""
    rule = {"days_before": None, "clock": None, "closed": None,
            "need_booking": None, "channel": None, "raw": text[:220]}

    if m := RE_DAYS_BEFORE.search(text):
        rule["days_before"] = int(m.group(1))
    rule["clock"] = _extract_clock(text)

    if m := RE_CLOSED.search(text):
        rule["closed"] = f"周{m.group(1)}闭馆"
    if RE_NO_BOOKING.search(text):
        rule["need_booking"] = False
    elif RE_NEED_BOOKING.search(text):
        rule["need_booking"] = True
    if m := RE_CHANNEL.search(text):
        rule["channel"] = m.group(1)
    return rule


def research_poi(name: str, city: str, limit: int = 5) -> tuple[dict, list]:
    """联网查询某景点的预约/放票规则，返回 (合并规则, 来源列表)。"""
    query = f"{city}{name} 门票 预约 放票时间 提前几天"
    items, engine = search_with_chain(query, limit=limit, role="web_search")
    sources = [{"title": it["title"], "url": it["url"]} for it in items]
    text = " ".join(it.get("snippet", "") + " " + it.get("title", "") for it in items)
    rule = parse_release_rule(text)
    rule["engine"] = engine
    return rule, sources


# ------------------------------------------------------------------ 时间计算
def compute_book_time(visit_date: str, rule: dict) -> tuple[str | None, str]:
    """返回 (抢票时间 'YYYY-MM-DD [HH:MM]' 或 None, 说明)。

    时刻未识别时只给日期（日历生成全天事件），不编造时刻。
    """
    if not visit_date:
        return None, "缺参观日期"
    try:
        vd = datetime.strptime(visit_date, "%Y-%m-%d")
    except ValueError:
        return None, "日期格式需 YYYY-MM-DD"
    if rule.get("days_before"):
        book_day = vd - timedelta(days=rule["days_before"])
        if rule.get("clock"):
            return f"{book_day:%Y-%m-%d} {rule['clock']}", f"提前{rule['days_before']}天放票"
        return f"{book_day:%Y-%m-%d}", f"提前{rule['days_before']}天放票（放票时刻未在来源中识别，建议当日尽早关注）"
    if rule.get("clock"):
        return None, f"有每日放票时刻({rule['clock']})但未识别提前天数，需确认放票窗口"
    return None, "未识别到明确放票规则"


# ------------------------------------------------------------------ 输出
def build_ics(title: str, actions: list) -> str:
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0",
             "PRODID:-//Hermes Travel Skill//Booking Timeline//CN", "CALSCALE:GREGORIAN"]
    for i, a in enumerate(actions):
        raw = a["book_at"]
        if len(raw) == 10:  # 仅日期 → 全天事件
            dt_line = f"DTSTART;VALUE=DATE:{datetime.strptime(raw, '%Y-%m-%d'):%Y%m%d}"
            alarm_line = "TRIGGER:-PT0M"
        else:
            dt_line = f"DTSTART:{datetime.strptime(raw, '%Y-%m-%d %H:%M'):%Y%m%dT%H%M%S}"
            alarm_line = "TRIGGER:-PT30M"
        uid = f"book-{abs(hash(a['name'] + raw)) % 10**10}@hermes-travel"
        desc = f"规则: {a['rule_note']}\\n渠道: {a.get('channel') or '见来源'}\\n来源: {a.get('source_url', '')}"
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{datetime.now():%Y%m%dT%H%M%S}",
            dt_line,
            f"SUMMARY:{esc('🎫 抢票: ' + a['name'] + ' (' + a['visit_date'] + ' 参观)')}",
            f"DESCRIPTION:{esc(desc)}",
            "BEGIN:VALARM", alarm_line, "ACTION:DISPLAY",
            f"DESCRIPTION:{esc('准备抢票: ' + a['name'])}", "END:VALARM",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="行前票务时间线生成器")
    ap.add_argument("trip_file", help="行程 JSON（title + items[name,city,visit_date]）")
    ap.add_argument("-o", "--output", default="booking_out", help="输出前缀（生成 .md 和 .ics）")
    args = ap.parse_args()

    with open(args.trip_file, "r", encoding="utf-8") as f:
        trip = json.load(f)
    title = trip.get("title", "行程")
    items = trip.get("items", [])

    actions, uncertain, skipped = [], [], []
    for it in items:
        name, city = it["name"], it.get("city", "")
        rule, sources = research_poi(name, city)
        src_url = sources[0]["url"] if sources else ""

        if rule.get("need_booking") is False:
            skipped.append({"name": name, "note": "无需预约", "source_url": src_url})
            continue

        book_at, note = compute_book_time(it.get("visit_date", ""), rule)
        entry = {
            "name": name, "city": city, "visit_date": it.get("visit_date", ""),
            "book_at": book_at, "rule_note": note,
            "channel": it.get("channel_hint") or rule.get("channel"),
            "closed": rule.get("closed"), "source_url": src_url,
            "raw": rule.get("raw", ""),
        }
        (actions if book_at else uncertain).append(entry)

    actions.sort(key=lambda a: a["book_at"])

    # markdown 行动表
    md = [f"# 🎫 购票行动表 — {title}", ""]
    if actions:
        md += ["## 需要抢/订的票（按时间排序）", "",
               "| 抢票时间 | 景点 | 参观日 | 规则 | 渠道 | 来源 |",
               "|---|---|---|---|---|---|"]
        for a in actions:
            md.append(f"| **{a['book_at']}** | {a['name']} | {a['visit_date']} | "
                      f"{a['rule_note']} | {a.get('channel') or '—'} | [链接]({a['source_url']}) |")
        md.append("")
    if uncertain:
        md += ["## ⚠️ 需人工确认规则", ""]
        for u in uncertain:
            md.append(f"- **{u['name']}**（{u['visit_date'] or '日期未定'}）：{u['rule_note']} "
                      f"· 原文摘要：{u['raw'][:100]}… [来源]({u['source_url']})")
        md.append("")
    if skipped:
        md += ["## 无需预约", ""] + [f"- {s['name']}（{s['note']}）" for s in skipped]

    md_path = args.output + ".md"
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md))

    ics_path = None
    if actions:
        ics_path = args.output + ".ics"
        with open(ics_path, "w", encoding="utf-8") as f:
            f.write(build_ics(title, actions))

    print(json.dumps({
        "actions": len(actions), "uncertain": len(uncertain), "skipped": len(skipped),
        "md": md_path, "ics": ics_path,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()