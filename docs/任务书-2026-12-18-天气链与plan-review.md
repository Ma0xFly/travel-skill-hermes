# 任务书：天气链（get_weather）与 行程时间账校验（plan_review）

日期：2026-12-18
来源：讨论线程「旅游租房 skill」中 @hermes 与 @coder 确认的口径。
顺序：T1 → T2 串行（两者都改 SKILL.md / README-HERMES.md，不可并行）。

---

## 0. 公共前提（两张票都适用）

- 仓库（skill 正本，Hermes 通过 `~/.hermes/skills/travel-skill` 软链到此处）：
  `/home/myx/.config/magpie/library/skills/travel-skill`
- 基线注意：当前工作区有**未提交改动**（`README-HERMES.md`、`SKILL.md`、`tools/sources_registry.py` 已修改；`tools/booking_timeline.py` 未跟踪）。
  **不得 reset / checkout / revert 这些文件**；基线提交 SHA 由派工消息给出，从该 SHA 新建分支开工。
- 只能用 Python 标准库（urllib / json / argparse / math / unittest 等），**不得新增第三方依赖**。
- 不 push、不开 PR、不关 issue；做完在本地分支提交，等验收。
- 密钥只从环境变量 / `~/.hermes/.env` 读取；不得把 key 值、内网地址写进代码、日志、文档、提交。
- 新代码中文注释写「为什么 / 边界条件」，不复述代码；不改与本票无关的文件。
- 不做 E2E/Playwright 类重依赖测试。

---

## T1：天气链 `get_weather(city, start_date, days)` + 统一 helper 天气入口

### 目标

1. 在 `tools/sources_registry.py` 提供**结构化**天气入口 `get_weather(city, start_date=None, days=3)`，按日期跨度分派：短窗和风、长窗/远日期 Open-Meteo；不走 `search_with_chain` 的 `(query, limit)` 字符串接口。
2. 删掉旧的 `WEATHER_KEY` 天气路径（`tools/weather_client.py`），`scripts/helper.py` 的 `handle_weather_request` 成为唯一天气入口并改为 `get_weather` 的薄封装。
3. 文档同步：`reference.md`、`README.md`、`README-HERMES.md`、`INSTALL.md`、`SKILL.md`。

### 文件集（只允许改这些）

- `tools/sources_registry.py`（改）
- `scripts/helper.py`（改）
- `tools/weather_client.py`（**删除**）
- `tools/config.py`（删 `WEATHER_KEY` / `WEATHER_BASE_URL`；保留其他）
- `tools/tool_types.py`（删 `WeatherCurrent` / `WeatherForecastItem` / `WeatherResult`，删前 grep 确认无其他引用）
- `.gitignore`（加 `/.cache/`）
- `reference.md`、`README.md`、`README-HERMES.md`、`INSTALL.md`、`SKILL.md`（改）

### 路由与降级规则（必须逐条实现）

1. **和风可用条件**（三条同时满足才走和风）：
   - `days <= 3`
   - `start_date` 落在 `[今天, 今天+2]`（和风 `/v7/weather/3d` 只覆盖今天起 3 天，必须按起始日判断，不能只看 days）
   - `start_date + days - 1 <= 今天 + 2`
   否则**直接走 Open-Meteo，不调用和风**（避免 3d 静默截断）。
2. 和风失败（缺 `QWEATHER_KEY` / `QWEATHER_API_HOST`、HTTP 错、返回空）→ 自动降级 Open-Meteo，并在 `warnings` 里写 `和风不可用：<原因摘要>`。
3. Open-Meteo 也失败 → 返回 `{"ok": False, "source": "none", "city": city, "error": "..."}`。
4. 和风与 Open-Meteo 不再挂在 `ENGINES` 上：从 `ENGINES` 删除 qweather 条目，原位置留注释指向 `get_weather`；`search_with_chain` 不改。
5. 用 `start_date` 时先校验 `YYYY-MM-DD`；不传默认今天（本机本地日期）。
6. Open-Meteo 窗口：最远 `今天+15`（16 天）。
   - `start_date < 今天` → 截到今天，`warnings` 写「起始日期早于今天，已从今天起报」。
   - `end > 今天+15` → 截断，`truncated=True`，`warnings` 写请求区间与实际区间。
   - `start_date > 今天+15` → `ok=False`，`error` 写明最远可报日期。
7. **坐标获取顺序**（国内优先高德，海外/失败才用 Open-Meteo geocoding）：
   - 先 `amap_client.geocode(city)` 取 `location`（"lng,lat"）。
   - 失败或坐标为空 → `https://geocoding-api.open-meteo.com/v1/search?name=<city>&count=1&language=zh`。
   - 坐标按 2 位小数取整。
   - **geocode 缓存**：文件 `<skill根>/.cache/weather_geo.json`，结构 `{ "<城市名>": {"lat": 31.22, "lon": 121.46, "provider": "amap"|"open-meteo"} }`；命中直接读，不重复请求；写文件失败忽略（不影响查询）；`.cache/` 必须进 `.gitignore`。
8. 超时：天气/geocode 请求 `timeout=15`（本机实测 Open-Meteo geocoding 首次约 8s，现有 `REQUEST_TIMEOUT=12` 不够稳）。
9. Open-Meteo 请求参数：
   `https://api.open-meteo.com/v1/forecast?latitude=&longitude=&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max,wind_direction_10m_dominant&timezone=auto&start_date=&end_date=`
   - `weather_code`（WMO）→ 中文 label 映射表（0 晴 / 1 晴间多云 / 2 多云 / 3 阴 / 45,48 雾 / 51,53,55 毛毛雨 / 56,57 冻毛毛雨 / 61,63,65 小中大 雨 / 66,67 冻雨 / 71,73,75 小中大 雪 / 77 雪粒 / 80,81,82 阵雨 / 85,86 阵雪 / 95 雷阵雨 / 96,99 雷阵雨伴冰雹；未知写 `未知(<code>)`）。
   - wind → `"{方位中文}风 {speed:.0f}km/h"`（8 方位：北/东北/东/东南/南/西南/西/西北）。
   - open-meteo 路径 `current=None`（不抓实况）。
10. 和风路径：现 `_call_qweather` 改造成结构化取数（`/geo/v2/city/lookup` → `/v7/weather/now` + `/v7/weather/3d`），**用 `textDay` 作 label、`tempMin/tempMax` 转 int、`precip_prob=None`、wind=`"{windDirDay} {windScaleDay}级"`**；`current` 字段：`{"label","temp_c","humidity","wind","report_time"}`（`temp_c` int，`humidity` str/int 均可但统一 int 或 null）。
11. 返回结构（`get_weather` 成功时）：

```json
{
  "ok": true,
  "city": "上海",
  "source": "qweather",
  "current": {"label": "多云", "temp_c": 8, "humidity": 64, "wind": "东北风 3级", "report_time": "2026-12-18T10:00+08:00"},
  "days": [
    {"date": "2026-12-18", "label": "晴", "low": 2, "high": 11,
     "precip_prob": 10, "wind": "东北风 3级", "source": "qweather"}
  ],
  "attribution": "数据来源：和风天气 QWeather",
  "truncated": false,
  "warnings": []
}
```

- `days[].date` 严格 `YYYY-MM-DD`，按日期升序，条数 = 请求区间被截断后的天数。
- `source`：实际命中的引擎（`qweather` / `open-meteo`）；`days[].source` 同。
- `attribution`：和风 → `数据来源：和风天气 QWeather`；Open-Meteo → `Weather data by Open-Meteo.com (CC BY 4.0)`。
- `low/high` 为 int，`precip_prob` 为 int(%) 或 null。

### helper 兼容处理（唯一天气入口）

- `scripts/helper.py` 删 `from weather_client import build_weather_summary`，改 `from sources_registry import get_weather`。
- `handle_weather_request(profile)` 保持函数签名，返回保持旧顶层键 `{"ok", "source", "data", "error"}`：
  - 入参兼容：`profile` 没有日期字段时 `start_date=None`（今天）；`days = profile.get("days") or 3`（`days` 来自 helper 现有 `N天` 解析，2–15）；不新增自然语言日期解析。
  - 成功：`{"ok": True, "source": result["source"], "data": {"city", "current", "forecast": result["days"], "travel_advice": [...], "attribution", "truncated", "warnings"}}`。
    - `forecast` 每项就是 `days[]` 的条目（date/label/low/high/precip_prob/wind/source）。
  - 失败：`{"ok": False, "source": "weather", "data": None, "error": "<get_weather 的 error>"}`。
  - `travel_advice` 沿用旧逻辑改写到新字段：label 含「雨」→ 室内/带雨具；`high >= 30` → 避正午；forecast 里有「大雨/暴雨/雷阵雨」→ 备室内点。
- `tools/weather_client.py` 整个文件删除；`config.py` 删 `WEATHER_KEY`、`WEATHER_BASE_URL`；`tool_types.py` 删天气三个 dataclass（先 grep 无引用）。
- 文档同步（必须全部替换旧说法，最终 `grep -rn "weather_client\|WEATHER_KEY\|WEATHER_BASE_URL"` 除 `.git` 外**零命中**）：
  - `reference.md`：§6.4 天气结果示例改成新 `forecast` 字段；§8.2 `weather_client.py` 章节改写为 `sources_registry.get_weather` 说明；目录树删 weather_client。
  - `INSTALL.md`：删 `WEATHER_KEY` 行与环境变量说明、目录树同步。
  - `README.md`：天气信源那行与 env 表改成「和风（≤3天且窗口在今起3天内，需 QWEATHER_KEY+QWEATHER_API_HOST）→ Open-Meteo（>3天/远日期/零 key 兜底，16 天）」。
  - `README-HERMES.md`：env 表删 WEATHER_KEY 行；weather 链小节改写为新分派规则、实测记录、缓存路径。
  - `SKILL.md` 文件导航：`tools/sources_registry.py` 那条补一句「天气查询入口 `get_weather(city, start_date, days)`，helper 天气请求即调它」。

### 验收命令（执行器必须真跑并把退出码、输出尾部贴回）

```bash
cd /home/myx/.config/magpie/library/skills/travel-skill
# 1) 短窗 → 和风，结构完整
python3 -c "import sys,json; sys.path.insert(0,'tools'); from sources_registry import get_weather; r=get_weather('上海'); print(json.dumps(r,ensure_ascii=False))"
# 期望：ok=true, source="qweather", len(days)==3, current 非空, attribution 非空

# 2) 长窗 → Open-Meteo，7 天
python3 -c "import sys,json; sys.path.insert(0,'tools'); from sources_registry import get_weather; r=get_weather('上海', days=7); print(json.dumps(r,ensure_ascii=False))"
# 期望：ok=true, source="open-meteo", len(days)==7, current=null

# 3) 远日期短窗也必须走 Open-Meteo（和风 3d 覆盖不到）
python3 -c "import sys,json,datetime as d; sys.path.insert(0,'tools'); from sources_registry import get_weather; s=(d.date.today()+d.timedelta(days=10)).isoformat(); r=get_weather('上海', start_date=s, days=2); print(json.dumps(r,ensure_ascii=False))"
# 期望：ok=true, source="open-meteo", len(days)==2, days[0].date==start_date

# 4) 模拟和风缺 key → 自动降级 Open-Meteo 且 warnings 有原因
env QWEATHER_KEY= python3 -c "import sys,json; sys.path.insert(0,'tools'); from sources_registry import get_weather; r=get_weather('上海', days=3); print(json.dumps(r,ensure_ascii=False))"
# 期望：ok=true, source="open-meteo", warnings 含「和风不可用」

# 5) 海外城市 → amap geocode 失败/落空 → Open-Meteo geocoding
python3 -c "import sys,json; sys.path.insert(0,'tools'); from sources_registry import get_weather; r=get_weather('Kyoto', days=3); print(json.dumps(r,ensure_ascii=False))"
# 期望：ok=true, source="open-meteo", len(days)==3

# 6) helper 唯一天气入口（自然语言，跨度为 7 天）
python3 -c "import sys,json; sys.path.insert(0,'scripts'); import helper; print(json.dumps(helper.route_request({'query':'上海未来7天天气怎么样，适合出游吗'}),ensure_ascii=False))"
# 期望：ok=true, data.forecast 长度 7, data 含 attribution/truncated/warnings/travel_advice

# 7) 旧 key/旧模块清零
grep -rn "weather_client\|WEATHER_KEY\|WEATHER_BASE_URL" --include='*.py' --include='*.md' . | grep -v '^\./\.git/' ; test ! -f tools/weather_client.py && echo DELETED
# 期望：grep 无输出；DELETED

# 8) 缓存落地且被忽略
ls -l .cache/weather_geo.json && git check-ignore .cache/weather_geo.json
# 期望：文件存在；check-ignore 输出 .cache/weather_geo.json

# 9) 语法与整体冒烟
python3 -m py_compile tools/*.py scripts/helper.py && echo COMPILE_OK
```

### 不做

- 不改 Exa/Tavily/小红书/B站/抖音/high德 POI 链，不改 `booking_timeline.py`。
- 不做逐小时预报、空气质里、历史天气、天气告警推送。
- 不新增第三方依赖；不把缓存写进仓库跟踪文件。
- 不改上游来源无关的英文注释。

---

## T2：`tools/plan_review.py` 行程时间账校验（高德实算版）

### 目标

新建 CLI：读扩展后的 `trip.json`，用高德 geocode + plan_route 实算每段交通，校验每日时间账与日期覆盖，输出逐日时间账报告；作为多日行程交付前的硬闸门。

### 文件集（只允许改这些）

- `tools/plan_review.py`（新建）
- `tests/test_plan_review.py`（新建，stdlib `unittest`）
- `tests/fixtures/plan_review/{pass,timeout,missing_day}.json`（新建）
- `SKILL.md`、`reference.md`、`README-HERMES.md`（改：硬规则 + 字段表）
- 不改 `tools/booking_timeline.py`（它只读 `title`/`items`，对新增 `days` 天然兼容，**不要动它**）

### 输入 schema（严格：未知键报错；顶层允许 `items`）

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

### 计算与判定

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

### 三个 fixture 与断言（`tests/test_plan_review.py` 必须逐条断言）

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

### SKILL.md / reference.md 增补（必须写死）

- `SKILL.md` 新增硬规则（放在「行前票务时间线」之后）：
  - 产出多日行程（≥2 天）定稿前**必须**先跑：
    `python3 tools/plan_review.py trip.json -o plan_review_out`
  - `status` 为 `pass` 才可当完整通过交付；`incomplete`（缺 start/end）必须在交付物里写明「首末段未纳入」或补齐 `start`/`end` 重跑；`fail` 必须改行程（拆天/删点/调 window/补缓冲），**不得只改数字凑通过**。
  - `trip.json` 格式示例（含 days 字段）贴进 SKILL.md 或 reference.md，并注明 `items` 同时供 `booking_timeline.py` 使用。
  - 文件导航加 `tools/plan_review.py`。
- `reference.md` 增加 `plan_review.py` 字段表与退出码表。
- `README-HERMES.md` 增补一条：本票实测记录 + 坑（高德 transit 需 city、未验证放行阈值 30 分钟）。

### 验收命令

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

### 不做

- 不改 `booking_timeline.py`；不做跨次运行的路线缓存（仅运行内缓存）；不做开放时间/门票到场校验；不做跨天优化排序；不做地图渲染；不做预算；不新增依赖。

---

## 交付与验收口径

- 两张票分别提交（各自 commit），提交信息中文写清改了什么；贴回：命令、退出码、测试输出尾部、提交 SHA。
- 验收默认 NEEDS WORK；跨票接缝（helper 天气入口、`grep` 清零、三个 fixture 的实际 stdout/exit code）由 @coder 重跑。
- 越界改文件、新增依赖、push/PR/关 issue → 直接退回。

---

## T3（候选，用户提出）：租房地图视觉抄 Travel-Story 的「叙事纸色」

### 目标

只改租房 skill 单文件地图的视觉层（CSS/JS 模板），抄 Travel-Story 设计系统里适配 Leaflet + 高德栅格的部分：暖纸色、降噪底图、衬线标题、聚焦交互。**不换底图栈**（继续 Leaflet + 高德栅格，保留 GCJ-02 对齐与离线降级）。

### 文件集（只允许改这个文件）

- `/home/myx/.hermes/skills/life/rental-search/scripts/build_map.py`（只动顶部 `HTML` 模板字符串里的 CSS 与少量 JS；不碰 `fetch/from_scan/load_listings/main` 的数据逻辑）

参考色板（来自 Travel-Story `app/globals.css` 与 `lib/map/style.ts`，可直接引用数字）：
`--paper #f6f1e4`、`--paper-2 #efe8d6`、`--ink #26211a`、`--ink-2 #51483a`、`--muted #8a7f6c`、`--line #d9cdb2`、`--accent #e4572e`、`--teal #4a7c89`、`--water #c9dde3`、`--land #e3e9d7`

### 要求

1. **侧栏改浅纸色主题**：`body`/`#side` 由暗色 `#0e1116` 改 `--paper #f6f1e4` 底 + `--ink #26211a` 字，表格线 `--line #d9cdb2`；标题用系统衬线栈 `"Songti SC","Noto Serif SC",serif`（**不引 Google Fonts**，单文件离线）。
   - **文字对比度**：`--muted #8a7f6c` 在 `--paper` 上只有 3.49:1，**不得用于正文/表格字/脚注**；次要文字统一用 `#6b6151`（对 `#f6f1e4` 5.39:1、对 `--paper-2 #efe8d6` 4.98:1）。主文字 `--ink #26211a`（14.16:1）或 `--ink-2 #51483a`（7.96:1）。
2. **通勤分档色保留语义、降饱和且过对比度**：沿用 5 档（≤10 分 / 10-20 / 20-30 / >30 / 未测），文字与点用同一套且对 `--paper` 均 ≥4.5:1：绿 `#3f6b52`(5.42) · 黄褐 `#7d6120`(5.17) · 橙 `#a04a1c`(5.33) · 红 `#9c3b2a`(6.06) · 未测灰 `#6b6151`(5.39)。（原提议的 `#4d7c5f/#b08a2e/#c9642f` 在纸色上只有 4.27/2.86/3.48，作文字不过关，弃用。）图例、点位、表格圆点同一套色。
3. **底图降噪（只挂瓦片层）**：CSS filter **只加在 `.leaflet-tile-pane`**（如 `saturate(.55) contrast(.92) brightness(1.04)`，可加轻微 sepia）；**不得**给 `#map`、`.leaflet-pane` 或 `.leaflet-map-pane` 加 filter/opacity——Leaflet 的 marker 在 `.leaflet-marker-pane`、距离圈在 `.leaflet-overlay-pane`，挂父层会把点位和距离圈一起洗灰并新建层叠上下文。瓦片失败提示 `#tilefail` 与距离圈、点位必须保持原样可读。
4. **Leaflet 控件/弹窗也要纸色**（不要白弹窗、黑控件配纸色页）：
   - `.leaflet-popup-content-wrapper`：`background: var(--paper)`、`color: var(--ink)`、`border: 1px solid var(--line)`、圆角 8px、`box-shadow` 用浅墨影；`.leaflet-popup-tip` 背景 `var(--paper)`；弹窗内链接统一 `#3f6b75`（5.21:1），不用默认蓝、**不要用 `#4a7c89`**（纸底上仅 4.11:1，作文字不过线）。
   - `.leaflet-control-zoom a`：背景 `var(--paper)`、字 `var(--ink)`、边框 `var(--line)`，hover 背景 `var(--paper-2)`。
   - `.leaflet-control-attribution`：背景 `rgba(246,241,228,.85)`、字 `#6b6151`（链接同色加深）。
   - 「全览（含远端房源）」按钮同步浅纸色（现为 `#1b2330` 暗色写死在 JS 里，需一并改）。
   - **内联旧色必须全部换掉**（在 `HTML` 模板里散落的写死颜色，不进主题就会在纸色页上剩蓝点/紫点/蓝链接/橙警告）：

     | 旧值（位置） | 换成 | 备注 |
     |---|---|---|
     | `.work` `#3b82f6`（工作点填充） | `#4a7c89` | 仅作 marker 填充，非文字（4.11:1 ≥3:1 图形线即可）；不得用于文字 |
     | `.worklabel` 字 `#93c5fd` / 边 `#2f4f7a`（1.60:1） | 纸底 `var(--paper)`、字 `var(--ink)`、边 `var(--line)`（若强调可用 `#3f6b75` 字） | 旧蓝字在纸底不可读 |
     | `.rent` `#a855f7`（房源点填充） | `#e4572e` | 仅作 marker 填充（3.27:1 ≥3:1 图形线） |
     | `.rentlabel` 框（现透明字 `#e6e8eb`） | 纸底 `var(--paper)`、字 `var(--ink)`、边 `var(--line)` | 价格标签在瓦片上要读得出 |
     | `.rentrow b` `#c084fc`（房源价格文字，2.34:1） | `#a04a1c`（5.33:1） | 文字 |
     | 全局 `a` `#58a6ff`（2.24:1） | `#3f6b75`（5.21:1），hover 用 `#2f5560` | 文字链接统一 |
     | `.warn` `#f0883e`（2.24:1） | `#a04a1c`（5.33:1） | 警告文字 |
     | `#tilefail` 橙字 `#f0b37e` / 橙底 `rgba(240,136,62,.12)` / 边 `#7d4a22`（1.63:1） | 纸底 `rgba(246,241,228,.92)`、字 `var(--ink)`、边 `var(--line)` | 仍保持「明显是告警」的边框即可 |
5. **聚焦交互**：点/悬停侧栏行时，当前 marker 放大、其余 marker 降透明度（`opacity .35`），移开恢复；现有 `flyTo` 与 popup 行为不变。
6. **开场取景**：首屏由 `fitBounds` 改为 `map.flyToBounds(near.pad(0.18), {duration: 1.2})`（若 `near` 为空保持现状）。
7. 字号不得比现状更小（表格 ≥11.5px、正文 ≥12px、脚注 ≥10.5px）；`#wrap` 的 720px 最小宽不变（验收以 720 为准）。

### 验收命令

```bash
cd /home/myx/.hermes/skills/life/rental-search/scripts
python3 -m py_compile build_map.py && echo COMPILE_OK
python3 build_map.py \
  --data ~/文档/日常生活/租房/数据/scan-soho-2026-11-05.json \
  --listings ~/文档/日常生活/租房/数据/listings-2026-11-09.json \
  --out ~/.hermes/profiles/coder/cache/scratch/rental-map-skin.html
```

- 用浏览器打开产物，截 **三张图**：① 1440 全览；② 720 全览；③ 点击一行后的聚焦态（截图文件名写清点了哪一行）。瓦片必须真加载，不能停在 tilefail；
- 在页面里执行 `document.documentElement.scrollWidth === window.innerWidth` 必须为 true（1440 与 720 都测）；
- 对比度验收：页面里的正文/表格字/脚注/图例文字对底色的对比度 ≥4.5:1（脚本算 WCAG：`#6b6151`/`#f6f1e4`=5.39、`#26211a`/`#f6f1e4`=14.16、四档色 5.42/5.17/5.33/6.06、未测灰 5.39；`#8a7f6c` 只允许出现在装饰性元素上）。可在浏览器里 `getComputedStyle` 抽 3–4 个正文/脚注/图例节点算一遍并贴结果；
- 点/悬停侧栏行后 `flyTo` + popup 正常、聚焦态生效（其余 marker 透明度 0.35）、popup 与 zoom 控件为纸色；**第 3 张截图必须能看出工作点（`#4a7c89` 纸色系青填充）、房源点（`#e4572e` 橙红填充）、弹窗/侧栏链接（`#3f6b75` 深青）都是纸色系**，页面上不再出现 `#3b82f6 / #a855f7 / #58a6ff / #f0883e` 旧色（可在浏览器里 `querySelectorAll('*')` 扫 computedStyle 确认这几个色值零命中）;
- 原 `map-2026-11-09.html` 等既有产物不覆盖（输出到新路径）。

### 不做

- 不换 MapLibre / OpenFreeMap 矢量底图（要 WGS-84 坐标转换与瓦片代理，租房地图是决策面板不是叙事影片）。
- 不做地球自转、载具动画、镜头编排、FFmpeg 导出。
- 不改数据获取、通勤计算、侧栏表格列定义。

### 与 T1/T2 的关系

文件集不交叠（租房 skill vs 旅游 skill），**可与 T1/T2 并行**。

---

## T4（候选，未派，待用户批）：`plan_review` 名称/坐标解析增强

### 背景（实测）

T2 用真实高德跑 `pass.json` 时 2/3 段 `unverified`，原因是泛称 geocode 无结果：
`酒店 geocode 无结果`、`上海站 geocode 无结果`（只有「上海博物馆→豫园老街」实算 65 分钟）。首末段正好是「酒店→首站」「末站→车站」这种最容易写泛称的段，时间账会被系统性打折。

### 方案（三段式节点解析，优先级从高到低）

1. **显式坐标 `loc`**：`start`/`end`/`stops` 节点新增可选字段 `"loc": "lng,lat"`（**只接受 GCJ-02**，即高德坐标，正则校验 `^-?\d+(\.\d+)?,-?\d+(\.\d+)?$`）。有 `loc` 直接当坐标用、**不调 geocode**，分段来源标 `coord`；`name` 仍必填（报告可读），`city` 可省略。`ALLOWED_*_KEYS` 加 `loc`。**SKILL.md 必须写明「`loc` 只收 GCJ-02（高德/国内地图坐标），不要填 GPS/WGS-84 原始经纬度，会偏几百米」**；reference.md 字段表同写。
2. **geocode 失败 → POI 搜索回退（仅非泛称）**：`amap_client.search_poi(name, city)` 已有（返回 `PoiItem.location`）。仅当 top1 名称满足「包含查询词（查询词 ≥2 字）或查询词包含 top1 名称」时采信其坐标，来源标 `amap_poi`；否则仍 `unverified`。
3. **泛称检测（归一化后精确匹配，禁止子串匹配）**：
   - 归一化 = 去首尾空白并把中间空白（含全角空格）去掉；然后**整串精确匹配**正则 `^(酒店|宾馆|民宿|客栈|住处|车站|火车站|机场|码头)(附近|周边)?$`。
   - 命中且没有 `loc` → 校验期给 warning「疑似泛称名称，请改具体店名/站名或补 `loc`」；**命中泛称的节点禁止走第 2 步 POI 回退**（否则会随便抓一个酒店当起点，比 unverified 更糟）；geocode 失败照旧记 `unverified`。
   - **不得用子串/包含判断**：`如家酒店`、`全季酒店`、`虹桥火车站` 都是具体名称，子串匹配会误杀；这是硬边界。
4. **SKILL.md / reference.md**：`trip.json` 的 `start`/`end`/`stops` 写具体名称（「上海虹桥站」「全季酒店(虹桥店)」）或已知 GCJ-02 坐标直接写 `loc`；禁止只写「酒店」「车站」；写明 `loc` 坐标系口径（见第 1 条）。字段表补 `loc` 与 `amap_poi`/`coord` 来源。

### 单测新增（`tests/test_plan_review.py`，仍离线注入假函数）

- `loc` 直填：断言 geocode 未被调用、分段来源 `coord`、用时正常计入；非法格式（如 `"121.47"`、`"121.47,31.23,5"`）判 error。
- 非泛称 geocode 失败 + 假 POI 命中「上海站」→ 来源 `amap_poi`、不再 unverified。
- 「酒店」「酒店 附近」「火车站周边」无 loc → 出现泛称 warning，且不触发 POI 回退（`search_fn` 未被调用）。
- **`如家酒店`、`全季酒店`、`虹桥火车站` 不得判为泛称**（子串匹配回归钉子：这三个名字 geocode 失败时允许走 POI 回退、且不产生泛称 warning）。
- 泛称 + geocode 失败 → 仍 `unverified`，原有放行规则不变。

### 真实高德冒烟

把 `pass.json` 的 `start` 改「全季酒店(上海人民广场店)」、`end` 改「上海虹桥站」（或补 `loc`）重跑，`unverified_segments` 期望 0、首末段有实算分钟数；原 fixture 保留作泛称样例。

### 工时与文件集

约 0.5 天；文件：`tools/plan_review.py`、`tests/test_plan_review.py`、`SKILL.md`、`reference.md`（`amap_client.py` 已有 `search_poi`，不用改）。与 T3 文件集不交叠，可并行。
