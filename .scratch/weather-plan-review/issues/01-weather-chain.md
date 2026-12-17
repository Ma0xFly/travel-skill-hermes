# 01: 天气链 get_weather + helper 统一天气入口

**Blocked by:** None (can start immediately)

**Status:** done

> 2026-12-18 验收通过（ticket/01-weather-chain @ 40faee3 → main fast-forward）。主控重跑（真实接口）：ACC1 上海短窗 qweather 3 天 + current + attribution；ACC2 7 天 open-meteo 7 条；ACC3 今天+10/2 天 open-meteo 且 days[0]=start；ACC4 `QWEATHER_KEY=` 降级 open-meteo + warnings「和风不可用」；ACC5 Kyoto 清缓存后走 open-meteo geocoding（cache provider=open-meteo）；ACC6 helper 7 天 forecast 含 attribution/truncated/warnings/travel_advice；ACC7 旧名（weather_client / WEATHER_BASE_URL / 独立词 WEATHER_KEY，排除任务书/工单原文）在 *.py/*.md 零命中、weather_client.py 已删；ACC8 .cache/weather_geo.json 存在且被 .gitignore 忽略；ACC9 py_compile OK。窗口边界：今天+2/days=1 走和风、今天+2/days=2 与 days=4 走 Open-Meteo、坏 start_date 报 YYYY-MM-DD、早于今天截断+warning。diff 仅 ticket 文件集 11 个文件。主控补丁 40faee3：Open-Meteo 最远可报日按 `min(本地今天, UTC 当天)+15` 截断（UTC+8 凌晨本地日期超前 UTC 一天，原本地 today+15 会被 API 400；修后 today+13/days=5 真实截断到 2027-01-01 成功）。

**文件集（只许动这些）:** `tools/sources_registry.py`、`scripts/helper.py`、`tools/weather_client.py`（删除）、`tools/config.py`、`tools/tool_types.py`、`.gitignore`、`reference.md`、`README.md`、`README-HERMES.md`、`INSTALL.md`、`SKILL.md`

> 以下为任务书 T1 原文（权威口径：`docs/任务书-2026-12-18-天气链与plan-review.md`）。

## 目标

1. 在 `tools/sources_registry.py` 提供**结构化**天气入口 `get_weather(city, start_date=None, days=3)`，按日期跨度分派：短窗和风、长窗/远日期 Open-Meteo；不走 `search_with_chain` 的 `(query, limit)` 字符串接口。
2. 删掉旧的 `WEATHER_KEY` 天气路径（`tools/weather_client.py`），`scripts/helper.py` 的 `handle_weather_request` 成为唯一天气入口并改为 `get_weather` 的薄封装。
3. 文档同步：`reference.md`、`README.md`、`README-HERMES.md`、`INSTALL.md`、`SKILL.md`。

## 文件集（只允许改这些）

- `tools/sources_registry.py`（改）
- `scripts/helper.py`（改）
- `tools/weather_client.py`（**删除**）
- `tools/config.py`（删 `WEATHER_KEY` / `WEATHER_BASE_URL`；保留其他）
- `tools/tool_types.py`（删 `WeatherCurrent` / `WeatherForecastItem` / `WeatherResult`，删前 grep 确认无其他引用）
- `.gitignore`（加 `/.cache/`）
- `reference.md`、`README.md`、`README-HERMES.md`、`INSTALL.md`、`SKILL.md`（改）

## 路由与降级规则（必须逐条实现）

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

## helper 兼容处理（唯一天气入口）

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

## 验收命令（执行器必须真跑并把退出码、输出尾部贴回）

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

## 不做

- 不改 Exa/Tavily/小红书/B站/抖音/high德 POI 链，不改 `booking_timeline.py`。
- 不做逐小时预报、空气质里、历史天气、天气告警推送。
- 不新增第三方依赖；不把缓存写进仓库跟踪文件。
- 不改上游来源无关的英文注释。
