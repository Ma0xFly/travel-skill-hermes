# 02: tools/plan_review.py 行程时间账校验（高德实算版）

**Blocked by:** 01（两者共用 SKILL.md / README-HERMES.md，必须等 01 验收合并后再开工）

**Status:** done

> 2026-12-18 验收通过（ticket/02-plan-review @ 415ff42 → main fast-forward）。主控重跑：py_compile COMPILE_OK；`python3 tests/test_plan_review.py -v` 11 tests OK（exit 0）；真实高德 CLI 冒烟 pass.json exit 0（status pass, travel 110, slack 130, 1 段 unverified 告警放行——「酒店」geocode 无结果，「上博→豫园/豫园→上海站」amap 实算）；timeout.json CLI exit 1（时间账超出 190 分钟 + 未验证 <30）；missing_day.json CLI exit 1（「日期未覆盖：2026-10-04」）；坏 JSON exit 2。额外核对：自填 available_minutes → 未知键 error；end.mode 覆盖末段生效；重复日期 error；某天无 stops → fail；items 缺失 / days 多一天允许。diff 仅文件集 8 个文件（tools/plan_review.py、tests/test_plan_review.py、3 个 fixture；SKILL.md / reference.md / README-HERMES.md），未动 tools/booking_timeline.py。

**文件集（只许动这些）:** `tools/plan_review.py`（新建）、`tests/test_plan_review.py`（新建）、`tests/fixtures/plan_review/{pass,timeout,missing_day}.json`（新建）、`SKILL.md`、`reference.md`、`README-HERMES.md`

> 以下为任务书 T2 原文（权威口径：`docs/任务书-2026-12-18-天气链与plan-review.md`）。

## 目标

新建 CLI：读扩展后的 `trip.json`，用高德 geocode + plan_route 实算每段交通，校验每日时间账与日期覆盖，输出逐日时间账报告；作为多日行程交付前的硬闸门。

## 文件集（只允许改这些）

- `tools/plan_review.py`（新建）
- `tests/test_plan_review.py`（新建，stdlib `unittest`）
- `tests/fixtures/plan_review/{pass,timeout,missing_day}.json`（新建）
- `SKILL.md`、`reference.md`、`README-HERMES.md`（改：硬规则 + 字段表）
- 不改 `tools/booking_timeline.py`（它只读 `title`/`items`，对新增 `days` 天然兼容，**不要动它**）

## 输入 schema（严格：未知键报错；顶层允许 `items`）

```json
{
  "title": "可选",
  "items": [{"name": "…", "city": "…", "visit_date": "YYYY-MM-DD"}],
  "spatial_notes": "必填非空：解释同区域为何拆天 / 为何折返",
  "days": [{
    "date": "YYYY-MM-DD",
    "city": "上海",
    "window": ["09:00", "20:00"],
    "start": {"name": "酒店", "city": "可选"},
    "end": {"name": "上海站", "city": "可选", "mode": "可选"},
    "fixed": [{"label": "…", "start": "HH:MM", "end": "HH:MM"}],
    "stops": [{"name": "…", "city": "可选，缺省继承 day.city", "visit_minutes": 180,
               "basis": "必填非空：时长依据，如官网建议 3h", "mode": "可选"}],
    "meal_rest_minutes": 90,
    "buffer_minutes": 30
  }]
}
```

- `start`/`end` 可写成字符串（等价 `{"name": s}`）或对象；`city` 缺省继承 `day.city`。
- `stops[].mode` 表示「到达该 stop 的那一段」的交通方式；`end.mode` 表示末段；缺省走自动规则。可选值：`walking|transit|driving`。
- `day.city` 必填（跨城点用 `stops[].city` 覆盖）。
- `fixed` 为可选（如固定场次/午休不可动），区间必须落在 `window` 内且不重叠。
- 顶层 `items` 若存在：每条的 `visit_date` 必须出现在 `days[].date` 中（days 可多、不可漏）；`days[].date` 不可重复。

## 计算与判定

1. `available_minutes = window 时长 − Σ fixed 时长`，必须 ≥1，否则输入错误。
2. 节点链：`[start] + stops + [end]`；相邻连成段。
   - 缺 `start` 或缺 `end` → 当天标记 `incomplete`，报告/告警写「首末段未纳入」；整体 `status="incomplete"`（不算完整通过）。
3. 每节点先 geocode（按 `(name, city)` 在本次运行内缓存）：高德 `amap_client.geocode(name, city)` 取 `location`（"lng,lat"）。
4. 每段：
   - 方式：作者给的 `mode` 优先；否则用两节点坐标算**直线距离**（仅用于选方式，**绝不当用时**）：`<1500m → walking`，否则 `transit`。
   - 用时：`amap_client.plan_route(origin_loc, dest_loc, city, mode)`，`duration_s` 向上取整到分钟（`math.ceil(s/60)`）。
   - `transit` 需要城市参数：用**起点节点**的 city；缺 city → 该段 `unverified`。
   - geocode 失败、坐标缺失、route 返回 `ok=False`/无时长 → 该段 `unverified`（记录原因），**不许用直线距离估分钟数**。
5. 每日汇总：
   - `travel_minutes` = 已实算各段分钟之和；`unverified_segments` = 未验证段数。
   - `visit_minutes` = Σ stops.visit_minutes；`total_known = travel_minutes + visit_minutes + meal_rest_minutes + buffer_minutes`。
   - `slack_minutes = available_minutes − total_known`。
   - `total_known > available_minutes` → fail，错误信息写清日期与超出分钟数。
   - `unverified_segments > 0`：`slack_minutes >= 30` → 告警放行（day verdict=`pass_with_warnings`，整体仍算 pass）；`slack_minutes < 30` → fail（错误写「未验证段 N 处且余量 X 分钟 < 30 分钟」）。
6. 优先级与状态/退出码（全局结论取最严重）：

| status | 退出码 | 含义 |
|---|---|---|
| `pass` | 0 | 完整（有 start/end）、无超时、无未验证；或未验证段缓冲 ≥30 已告警放行 |
| `fail` | 1 | 任一：时间账超出、未验证段缓冲 <30、日期覆盖漏日、某天无 stops |
| `error` | 2 | JSON 解析失败 / schema 非法（未知键、时间格式、window 倒置、fixed 越界重叠、basis 或 spatial_notes 为空） |
| `incomplete` | 3 | 其余都过，但有天缺 `start` 或 `end`（首末段未纳入） |

7. 可注入测试缝：`review_trip(trip, *, geocode_fn=None, route_fn=None) -> dict`。
   - `geocode_fn(name, city) -> "lng,lat" | None`，默认调 `amap_client.geocode`；
   - `route_fn(origin_loc, dest_loc, city, mode) -> {"ok": bool, "duration_s": int, "distance_m": int|None, "error": str|None}`，默认调 `amap_client.plan_route`。
   - 单测必须注入假函数、不联网。
8. CLI：`python3 tools/plan_review.py trip.json [-o review_out]`
   - stdout 打一行 JSON 摘要：`{"status","exit","days":[{"date","available_minutes","travel_minutes","visit_minutes","meal_rest_minutes","buffer_minutes","slack_minutes","unverified_segments","verdict"}],"warnings":[],"errors":[]}`。
   - 退出码按上表。
   - `-o` 时写 `<prefix>.md`：标题「⏱ 行程时间账校验 — {title}」+ 结论 + 逐日时间账表（日期/窗口/可用/交通(实算)/游览/餐休/缓冲/余量/判定）+ 分段明细表（日期/段/方式/距离/用时/来源 amap|unverified）+ 告警 + 错误。
   - 耗时打印到 stderr 可选，不强制。

## 三个 fixture 与断言（`tests/test_plan_review.py` 必须逐条断言）

测试内假数据（所有用例共享）：
- 假 geocode：`酒店→"121.4700,31.2300"`，`上海博物馆→"121.4900,31.2400"`，`豫园老街→"121.4910,31.2385"`，`上海站→"121.4500,31.2200"`。
- 假 route：`(酒店→上博, transit)=1200s`，`(上博→豫园, walking)=300s`，`(豫园→上海站, transit)=2100s`（分钟：20/5/35，合计 60）；其它组合返回 `ok=False`。
- 自动方式预期（直线距离阈值 1500m）：酒店→上博 transit、上博→豫园 walking、豫园→上海站 transit。

**fixture 1 `tests/fixtures/plan_review/pass.json`**

```json
{
  "title": "上海一日-通过样例",
  "items": [{"name": "上海博物馆", "city": "上海", "visit_date": "2026-10-03"}],
  "spatial_notes": "两点同属黄浦片区，步行衔接，无折返。",
  "days": [{
    "date": "2026-10-03", "city": "上海", "window": ["09:00", "20:00"],
    "start": {"name": "酒店"}, "end": {"name": "上海站"},
    "stops": [
      {"name": "上海博物馆", "visit_minutes": 180, "basis": "官网建议 2-3 小时"},
      {"name": "豫园老街", "visit_minutes": 120, "basis": "含午餐逛店约 2 小时"}
    ],
    "meal_rest_minutes": 90, "buffer_minutes": 30
  }]
}
```

断言：`status=="pass"`、exit 0；`available_minutes==660`、`travel_minutes==60`、`visit_minutes==300`、`meal_rest_minutes==90`、`buffer_minutes==30`、`slack_minutes==180`、`unverified_segments==0`、`warnings==[]`；分段方式序列 `["transit","walking","transit"]`；写出的 md 含「pass」。

**fixture 2 `tests/fixtures/plan_review/timeout.json`**

```json
{
  "title": "上海一日-超时样例",
  "items": [{"name": "上海博物馆", "city": "上海", "visit_date": "2026-10-04"}],
  "spatial_notes": "同上。",
  "days": [{
    "date": "2026-10-04", "city": "上海", "window": ["09:00", "18:00"],
    "start": {"name": "酒店"}, "end": {"name": "上海站"},
    "stops": [
      {"name": "上海博物馆", "visit_minutes": 300, "basis": "含临展约 5 小时"},
      {"name": "豫园老街", "visit_minutes": 240, "basis": "含晚餐约 4 小时"}
    ],
    "meal_rest_minutes": 60, "buffer_minutes": 20
  }]
}
```

断言：`status=="fail"`、exit 1；`available_minutes==540`、`travel_minutes==60`、`slack_minutes==-140`；`errors` 中至少一条同时含 `"2026-10-04"` 和 `"140"`；md 含「超出」与「140」。

**fixture 3 `tests/fixtures/plan_review/missing_day.json`**

```json
{
  "title": "上海两日-漏日样例",
  "items": [
    {"name": "上海博物馆", "city": "上海", "visit_date": "2026-10-03"},
    {"name": "豫园老街", "city": "上海", "visit_date": "2026-10-04"}
  ],
  "spatial_notes": "同上。",
  "days": [{
    "date": "2026-10-03", "city": "上海", "window": ["09:00", "20:00"],
    "start": {"name": "酒店"}, "end": {"name": "上海站"},
    "stops": [
      {"name": "上海博物馆", "visit_minutes": 180, "basis": "官网建议 2-3 小时"},
      {"name": "豫园老街", "visit_minutes": 120, "basis": "含午餐逛店约 2 小时"}
    ],
    "meal_rest_minutes": 90, "buffer_minutes": 30
  }]
}
```

断言：`status=="fail"`、exit 1；`errors` 至少一条含 `"2026-10-04"` 且含「未覆盖」；已有的 10-03 那天本身数值仍正确（`slack_minutes==180`）。

**额外单测（同一测试文件，用内联 dict 改上述 fixture 或用例）**

1. 缺 `start` 和 `end`（pass 去掉两键）→ `status=="incomplete"`、exit 3，`warnings` 与 md 都含「首末段未纳入」。
2. 一段 route 失败（`(酒店→上博)` 返回 ok=False）：
   - 原 pass fixture → 验证段 40 分钟、`total=40+300+90+30=460`、`slack=200 >= 30` → `status=="pass"`、exit 0、`unverified_segments==1`、warnings 非空、day verdict `pass_with_warnings`。
   - 把 stops 改为 `visit_minutes 380/120`（合计 500）→ `total=40+500+90+30=660`、slack 0 <30 → `status=="fail"`、exit 1，错误含「未验证」与「30」。
3. `mode` 覆盖：给长段 stop 写 `"mode":"walking"` → 断言假 route 收到 mode=="walking"。
4. 跨城：`day.city="上海"`、第二个 stop `city="苏州"` → 断言 geocode 收到 city=="苏州"（该 stop），且 上博→苏州 段 route 的 city 参数是起点城市 `"上海"`。
5. `fixed`：window 09:00–18:00 + fixed 12:00–13:30 → `available_minutes==450`。
6. schema 错误：顶层未知键 / window `["20:00","09:00"]` / `basis":""` / `spatial_notes":""` → `status=="error"`、exit 2。

## SKILL.md / reference.md 增补（必须写死）

- `SKILL.md` 新增硬规则（放在「行前票务时间线」之后）：
  - 产出多日行程（≥2 天）定稿前**必须**先跑：
    `python3 tools/plan_review.py trip.json -o plan_review_out`
  - `status` 为 `pass` 才可当完整通过交付；`incomplete`（缺 start/end）必须在交付物里写明「首末段未纳入」或补齐 `start`/`end` 重跑；`fail` 必须改行程（拆天/删点/调 window/补缓冲），**不得只改数字凑通过**。
  - `trip.json` 格式示例（含 days 字段）贴进 SKILL.md 或 reference.md，并注明 `items` 同时供 `booking_timeline.py` 使用。
  - 文件导航加 `tools/plan_review.py`。
- `reference.md` 增加 `plan_review.py` 字段表与退出码表。
- `README-HERMES.md` 增补一条：本票实测记录 + 坑（高德 transit 需 city、未验证放行阈值 30 分钟）。

## 验收命令

```bash
cd /home/myx/.config/magpie/library/skills/travel-skill
python3 -m py_compile tools/plan_review.py && echo COMPILE_OK

# 离线单测（含 3 个 fixture + 6 组额外用例）
python3 tests/test_plan_review.py -v ; echo "exit=$?"

# 三个 fixture 的 CLI 行为（注入假函数由单测覆盖；CLI 用真实高德跑 pass 样例做冒烟）
python3 tools/plan_review.py tests/fixtures/plan_review/pass.json -o /tmp/plan_review_smoke ; echo "smoke_exit=$?"
cat /tmp/plan_review_smoke.md

# 确认没动 booking_timeline 与新字段兼容：用带 days 的 trip.json 跑 booking 的读入（不联网的部分）
python3 -c "import json; t=json.load(open('tests/fixtures/plan_review/pass.json')); assert 'items' in t and 'days' in t; print('COMPAT_OK')"
```

期望：单测全部通过（exit 0）；真实高德冒烟 `pass.json` 退出码 0（若当时高德接口失败，至少 `unverified` 要出现在告警里、不能崩）；`git status --short` 只出现本节文件集。

## 不做

- 不改 `booking_timeline.py`；不做跨次运行的路线缓存（仅运行内缓存）；不做开放时间/门票到场校验；不做跨天优化排序；不做地图渲染；不做预算；不新增依赖。
