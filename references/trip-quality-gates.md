# 行程质量闸门：每日时间账

多日行程最容易「看起来合理、执行时塞不下」。本文件是 `tools/plan_review.py` 的输入契约与判定口径；脚本未就绪时按同一口径手工核算。

## trip.json 结构

```json
{
  "title": "…",
  "items": [{"name": "故宫博物院", "city": "北京", "visit_date": "2026-10-03"}],
  "spatial_notes": "必填：解释同区域为何拆天 / 为何折返",
  "days": [{
    "date": "2026-10-03",
    "city": "北京",
    "window": ["09:00", "21:00"],
    "start": {"name": "酒店", "city": "北京"},
    "end": {"name": "北京南站", "city": "北京"},
    "fixed": [{"label": "返程高铁", "start": "18:30", "end": "20:10"}],
    "stops": [{"name": "故宫博物院", "visit_minutes": 180, "basis": "官网建议 3h", "mode": "transit"}],
    "meal_rest_minutes": 90,
    "buffer_minutes": 30
  }]
}
```

- `start` / `end` 可写字符串或对象；`city` 缺省继承 `day.city`。
- `stops[].mode` 表示「到达该站那一段」的交通方式，`end.mode` 表示末段；可选 `walking|transit|driving`，缺省按两节点直线距离 `<1500m` 步行、否则公交（直线距离只用于选方式，绝不当用时）。
- `fixed` 必须落在 `window` 内且不重叠；`available = window − Σfixed`。
- 顶层 `items` 与 `booking_timeline.py` 共用，新增 `days` 不影响票务脚本。

## 计算口径

1. 节点链 `[start] + stops + [end]`，相邻成段。
2. geocode 按 `(name, city)` 解析并在运行内缓存；同名多地必须靠 city 区分。
3. 每段用高德 `plan_route` 实算 `duration_s`，分钟向上取整；transit 传**起点** city。
4. `travel_minutes` = 已实算段之和；`visit_minutes` = Σ visit；`total = travel + visit + meal_rest + buffer`；`slack = available − total`。
5. geocode / route 失败 → 该段 `unverified`，禁止用直线距离或经验值补分钟。

## 状态与退出码

| status | exit | 条件 |
|---|---|---|
| pass | 0 | 无超时、无未验证；或未验证段 `slack ≥30`（pass_with_warnings） |
| fail | 1 | 时间账超出 / 未验证且 `slack <30` / 日期覆盖漏日 / 某天无 stops |
| error | 2 | JSON 或 schema 非法（未知键、时间格式、window 倒置、fixed 越界重叠、basis 或 spatial_notes 为空） |
| incomplete | 3 | 其余通过，但某天缺 `start` 或 `end`（首末段未纳入） |

## 硬规则

- `available` 由脚本计算，不接受行程作者填写；超时必须改行程，不能改数字。
- 缺 `start` / `end` 的日子不能算「完整通过」，交付物必须写明「首末段未纳入」。
- 多日行程定稿前跑：`python3 tools/plan_review.py trip.json -o plan_review_out`；`pass` 才算通过，`fail` 必须改行程后重跑。
- 报告贴进交付物：逐日时间账表 + 分段明细（方式 / 距离 / 用时 / 来源 amap|unverified）。

## 测试要点（实现或改动脚本时）

- 离线单测必须注入 `geocode_fn` / `route_fn` 假函数，不联网。
- 至少覆盖：通过、超时、漏日、缺首末段、未验证两档、mode 覆盖、跨城 city 传递、fixed 扣减、schema 错误。
