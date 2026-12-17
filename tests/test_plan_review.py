#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/plan_review.py 离线单测：全部注入假 geocode/route，不联网。"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
FIXTURES = ROOT / "tests" / "fixtures" / "plan_review"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import plan_review as pr  # noqa: E402

GEO = {
    "酒店": "121.4700,31.2300",
    "上海博物馆": "121.4900,31.2400",
    "豫园老街": "121.4910,31.2385",
    "上海站": "121.4500,31.2200",
}

ROUTE_OK = {
    ("121.4700,31.2300", "121.4900,31.2400", "transit"): (1200, 2100),
    ("121.4900,31.2400", "121.4910,31.2385", "walking"): (300, 190),
    ("121.4910,31.2385", "121.4500,31.2200", "transit"): (2100, 4300),
}


def fake_geocode(name, city):
    return GEO.get(name)


def fake_route(origin_loc, dest_loc, city, mode):
    hit = ROUTE_OK.get((origin_loc, dest_loc, mode))
    if hit:
        duration_s, distance_m = hit
        return {"ok": True, "duration_s": duration_s, "distance_m": distance_m, "error": None}
    return {"ok": False, "duration_s": 0, "distance_m": None, "error": "模拟路线失败"}


def load_fixture(name):
    with open(FIXTURES / name, "r", encoding="utf-8") as f:
        return json.load(f)


class PlanReviewFixtureTests(unittest.TestCase):
    def test_pass_fixture(self):
        trip = load_fixture("pass.json")
        result = pr.review_trip(trip, geocode_fn=fake_geocode, route_fn=fake_route)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["exit"], 0)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["errors"], [])

        day = result["days"][0]
        self.assertEqual(day["available_minutes"], 660)
        self.assertEqual(day["travel_minutes"], 60)
        self.assertEqual(day["visit_minutes"], 300)
        self.assertEqual(day["meal_rest_minutes"], 90)
        self.assertEqual(day["buffer_minutes"], 30)
        self.assertEqual(day["slack_minutes"], 180)
        self.assertEqual(day["unverified_segments"], 0)
        self.assertEqual(day["verdict"], "pass")
        self.assertEqual([seg["mode"] for seg in day["segments"]], ["transit", "walking", "transit"])

        md = pr.render_markdown(result)
        self.assertIn("pass", md)

    def test_timeout_fixture(self):
        trip = load_fixture("timeout.json")
        result = pr.review_trip(trip, geocode_fn=fake_geocode, route_fn=fake_route)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["exit"], 1)
        day = result["days"][0]
        self.assertEqual(day["available_minutes"], 540)
        self.assertEqual(day["travel_minutes"], 60)
        self.assertEqual(day["slack_minutes"], -140)
        self.assertTrue(
            any("2026-10-04" in err and "140" in err for err in result["errors"]),
            result["errors"],
        )
        md = pr.render_markdown(result)
        self.assertIn("超出", md)
        self.assertIn("140", md)

    def test_missing_day_fixture(self):
        trip = load_fixture("missing_day.json")
        result = pr.review_trip(trip, geocode_fn=fake_geocode, route_fn=fake_route)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["exit"], 1)
        self.assertTrue(
            any("2026-10-04" in err and "未覆盖" in err for err in result["errors"]),
            result["errors"],
        )
        day = result["days"][0]
        self.assertEqual(day["slack_minutes"], 180)
        self.assertEqual(day["verdict"], "pass")


class PlanReviewExtraCaseTests(unittest.TestCase):
    def test_missing_start_and_end_is_incomplete(self):
        trip = load_fixture("pass.json")
        del trip["days"][0]["start"]
        del trip["days"][0]["end"]
        result = pr.review_trip(trip, geocode_fn=fake_geocode, route_fn=fake_route)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["exit"], 3)
        self.assertTrue(any("首末段未纳入" in w for w in result["warnings"]), result["warnings"])
        self.assertEqual(result["days"][0]["verdict"], "incomplete")
        self.assertIn("首末段未纳入", pr.render_markdown(result))

    def test_unverified_pass_with_warnings_and_fail(self):
        trip = load_fixture("pass.json")

        def failing_first_route(origin_loc, dest_loc, city, mode):
            if origin_loc == GEO["酒店"] and dest_loc == GEO["上海博物馆"]:
                return {"ok": False, "duration_s": 0, "distance_m": None, "error": "模拟路线失败"}
            return fake_route(origin_loc, dest_loc, city, mode)

        result = pr.review_trip(trip, geocode_fn=fake_geocode, route_fn=failing_first_route)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["exit"], 0)
        day = result["days"][0]
        self.assertEqual(day["unverified_segments"], 1)
        self.assertEqual(day["travel_minutes"], 40)
        self.assertEqual(day["slack_minutes"], 200)
        self.assertEqual(day["verdict"], "pass_with_warnings")
        self.assertNotEqual(result["warnings"], [])

        trip2 = copy.deepcopy(trip)
        trip2["days"][0]["stops"][0]["visit_minutes"] = 380
        trip2["days"][0]["stops"][1]["visit_minutes"] = 120
        result2 = pr.review_trip(trip2, geocode_fn=fake_geocode, route_fn=failing_first_route)
        self.assertEqual(result2["status"], "fail")
        self.assertEqual(result2["exit"], 1)
        day2 = result2["days"][0]
        self.assertEqual(day2["travel_minutes"], 40)
        self.assertEqual(day2["slack_minutes"], 0)
        self.assertTrue(
            any("未验证" in err and "30" in err for err in result2["errors"]),
            result2["errors"],
        )

    def test_mode_override(self):
        trip = load_fixture("pass.json")
        trip["days"][0]["stops"][0]["mode"] = "walking"
        calls = []

        def recording_route(origin_loc, dest_loc, city, mode):
            calls.append((origin_loc, dest_loc, city, mode))
            if origin_loc == GEO["酒店"] and dest_loc == GEO["上海博物馆"] and mode == "walking":
                return {"ok": True, "duration_s": 1200, "distance_m": 2100, "error": None}
            return fake_route(origin_loc, dest_loc, city, mode)

        result = pr.review_trip(trip, geocode_fn=fake_geocode, route_fn=recording_route)
        self.assertEqual(result["status"], "pass")
        self.assertTrue(
            any(
                origin == GEO["酒店"] and dest == GEO["上海博物馆"] and mode == "walking"
                for origin, dest, _city, mode in calls
            ),
            calls,
        )

    def test_cross_city_geocode_and_transit_city(self):
        trip = load_fixture("pass.json")
        trip["days"][0]["stops"][1]["name"] = "苏州博物馆"
        trip["days"][0]["stops"][1]["city"] = "苏州"
        suzhou_loc = "120.6200,31.3000"
        geo_calls = []
        route_calls = []

        def cross_geocode(name, city):
            geo_calls.append((name, city))
            if name == "苏州博物馆":
                return suzhou_loc
            return GEO.get(name)

        def cross_route(origin_loc, dest_loc, city, mode):
            route_calls.append((origin_loc, dest_loc, city, mode))
            return {"ok": True, "duration_s": 600, "distance_m": 1000, "error": None}

        result = pr.review_trip(trip, geocode_fn=cross_geocode, route_fn=cross_route)
        self.assertEqual(result["status"], "pass")
        self.assertIn(("苏州博物馆", "苏州"), geo_calls)
        self.assertIn(("上海博物馆", "上海"), geo_calls)
        target = [
            call for call in route_calls
            if call[0] == GEO["上海博物馆"] and call[1] == suzhou_loc
        ]
        self.assertEqual(len(target), 1, route_calls)
        self.assertEqual(target[0][2], "上海")
        self.assertEqual(target[0][3], "transit")

    def test_fixed_minutes_deducted(self):
        trip = load_fixture("pass.json")
        trip["days"][0]["window"] = ["09:00", "18:00"]
        trip["days"][0]["fixed"] = [
            {"label": "午休", "start": "12:00", "end": "13:30"}
        ]
        result = pr.review_trip(trip, geocode_fn=fake_geocode, route_fn=fake_route)
        self.assertEqual(result["days"][0]["available_minutes"], 450)

    def test_schema_errors(self):
        base = load_fixture("pass.json")

        cases = []
        trip = copy.deepcopy(base)
        trip["unknown_key"] = 1
        cases.append(("top-level unknown", trip))

        trip = copy.deepcopy(base)
        trip["days"][0]["window"] = ["20:00", "09:00"]
        cases.append(("window inverted", trip))

        trip = copy.deepcopy(base)
        trip["days"][0]["stops"][0]["basis"] = ""
        cases.append(("empty basis", trip))

        trip = copy.deepcopy(base)
        trip["spatial_notes"] = ""
        cases.append(("empty spatial_notes", trip))

        trip = copy.deepcopy(base)
        trip["days"][0]["stops"][0]["mode"] = ["walking"]
        cases.append(("unhashable mode", trip))

        trip = copy.deepcopy(base)
        trip["days"][0]["start"]["mode"] = "walking"
        cases.append(("start.mode unknown key", trip))

        for label, case in cases:
            with self.subTest(label=label):
                result = pr.review_trip(case, geocode_fn=fake_geocode, route_fn=fake_route)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["exit"], 2)
                self.assertTrue(result["errors"])

        # 额外 schema 边界：时间格式 / fixed 越界 / fixed 重叠
        for label, mutate in [
            (
                "bad time format",
                lambda t: t["days"][0]["window"].__setitem__(0, "9:00"),
            ),
            (
                "fixed out of window",
                lambda t: t["days"][0].__setitem__(
                    "fixed", [{"label": "早班车", "start": "08:00", "end": "09:00"}]
                ),
            ),
            (
                "fixed overlap",
                lambda t: t["days"][0].__setitem__(
                    "fixed",
                    [
                        {"label": "A", "start": "12:00", "end": "13:00"},
                        {"label": "B", "start": "12:30", "end": "14:00"},
                    ],
                ),
            ),
        ]:
            with self.subTest(label=label):
                trip = copy.deepcopy(base)
                mutate(trip)
                result = pr.review_trip(trip, geocode_fn=fake_geocode, route_fn=fake_route)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["exit"], 2)


class PlanReviewCLITests(unittest.TestCase):
    def test_cli_stdout_and_markdown(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prefix = str(Path(tmpdir) / "plan_review_out")
            buf = io.StringIO()
            with mock.patch.object(pr, "_default_geocode", fake_geocode), \
                    mock.patch.object(pr, "_default_route", fake_route), \
                    contextlib.redirect_stdout(buf):
                code = pr.main([str(FIXTURES / "pass.json"), "-o", prefix])
            self.assertEqual(code, 0)
            lines = [line for line in buf.getvalue().splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            payload = json.loads(lines[0])
            self.assertEqual(payload["status"], "pass")
            self.assertEqual(payload["exit"], 0)
            self.assertEqual(set(payload.keys()), {"status", "exit", "days", "warnings", "errors"})
            self.assertEqual(set(payload["days"][0].keys()), set(pr.SUMMARY_DAY_KEYS))
            md_path = Path(prefix + ".md")
            self.assertTrue(md_path.exists())
            self.assertIn("pass", md_path.read_text(encoding="utf-8"))

    def test_cli_timeout_exit_code(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prefix = str(Path(tmpdir) / "timeout_out")
            buf = io.StringIO()
            with mock.patch.object(pr, "_default_geocode", fake_geocode), \
                    mock.patch.object(pr, "_default_route", fake_route), \
                    contextlib.redirect_stdout(buf):
                code = pr.main([str(FIXTURES / "timeout.json"), "-o", prefix])
            self.assertEqual(code, 1)
            payload = json.loads(buf.getvalue().strip())
            self.assertEqual(payload["status"], "fail")
            self.assertEqual(payload["exit"], 1)
            md = (Path(prefix + ".md")).read_text(encoding="utf-8")
            self.assertIn("超出", md)
            self.assertIn("140", md)


if __name__ == "__main__":
    unittest.main()
