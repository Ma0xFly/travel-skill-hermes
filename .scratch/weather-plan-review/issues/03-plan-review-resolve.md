# 03: plan_review 名称/坐标解析增强（loc / POI 回退 / 泛称检测）

**Blocked by:** None (can start immediately；T2 已合并在 main)

**Status:** done

> 2026-12-18 验收通过（ticket/03-plan-review-resolve @ abc3b3b → main fast-forward）。主控重跑：py_compile OK；`python3 tests/test_plan_review.py -v` 19 tests OK（exit 0）；独立脚本复核（自写假函数）：loc 直填不调 geocode 且 segments source `coord/amap/coord`；loc 非法（`121.47`、`121.47,31.23,5`、`abc,def`、带空格）→ error exit 2；非泛称 geocode 失败 → search_poi top1 命中 → `amap_poi`；top1 名字不匹配 → `unverified`「POI 未命中」；泛称矩阵（酒店/宾馆/民宿/客栈/住处/车站/火车站/机场/码头 × 附近/周边、全角空格、前后空白）全 True，`如家酒店/全季酒店/虹桥火车站/上海站/虹桥机场T2/酒店大堂/附近酒店` 全 False；泛称无 loc → warning「疑似泛称名称…」且 search_fn 未被调用、段 `unverified`；泛称带 loc → 无 warning 且 `coord`；三个具体名 geocode 失败 → 允许 POI 回退、无 warning、`amap_poi`。真实高德冒烟（/tmp 改 pass.json）：start「人民广场附近」+loc 121.4745,31.2294、end「上海虹桥站」→ exit 0，travel 93，slack 147，unverified 0，来源 coord/amap/amap；原 pass.json（泛称样例）→ exit 0，泛称 warning + 1 段 unverified（酒店）→ pass_with_warnings。diff 仅文件集 4 个文件（tools/plan_review.py、tests/test_plan_review.py、SKILL.md、reference.md），fixture 未动。

**文件集（只允许改这些）:** `tools/plan_review.py`、`tests/test_plan_review.py`、`SKILL.md`、`reference.md`

> 以下为任务书 T4 原文（权威口径：`docs/任务书-2026-12-18-天气链与plan-review.md` 的 T4 段）。

## 背景（实测）

T2 用真实高德跑 `pass.json` 时 2/3 段 `unverified`，原因是泛称 geocode 无结果：
`酒店 geocode 无结果`、`上海站 geocode 无结果`（只有「上海博物馆→豫园老街」实算 65 分钟）。首末段正好是「酒店→首站」「末站→车站」这种最容易写泛称的段，时间账会被系统性打折。

## 方案（三段式节点解析，优先级从高到低）

1. **显式坐标 `loc`**：`start`/`end`/`stops` 节点新增可选字段 `"loc": "lng,lat"`（**只接受 GCJ-02**，即高德坐标，正则校验 `^-?\d+(\.\d+)?,-?\d+(\.\d+)?$`）。有 `loc` 直接当坐标用、**不调 geocode**，分段来源标 `coord`；`name` 仍必填（报告可读），`city` 可省略。`ALLOWED_*_KEYS` 加 `loc`。**SKILL.md 必须写明「`loc` 只收 GCJ-02（高德/国内地图坐标），不要填 GPS/WGS-84 原始经纬度，会偏几百米」**；reference.md 字段表同写。
2. **geocode 失败 → POI 搜索回退（仅非泛称）**：`amap_client.search_poi(name, city)` 已有（返回 `PoiItem.location`）。仅当 top1 名称满足「包含查询词（查询词 ≥2 字）或查询词包含 top1 名称」时采信其坐标，来源标 `amap_poi`；否则仍 `unverified`。
3. **泛称检测（归一化后精确匹配，禁止子串匹配）**：
   - 归一化 = 去首尾空白并把中间空白（含全角空格）去掉；然后**整串精确匹配**正则 `^(酒店|宾馆|民宿|客栈|住处|车站|火车站|机场|码头)(附近|周边)?$`。
   - 命中且没有 `loc` → 校验期给 warning「疑似泛称名称，请改具体店名/站名或补 `loc`」；**命中泛称的节点禁止走第 2 步 POI 回退**（否则会随便抓一个酒店当起点，比 unverified 更糟）；geocode 失败照旧记 `unverified`。
   - **不得用子串/包含判断**：`如家酒店`、`全季酒店`、`虹桥火车站` 都是具体名称，子串匹配会误杀；这是硬边界。
4. **SKILL.md / reference.md**：`trip.json` 的 `start`/`end`/`stops` 写具体名称（「上海虹桥站」「全季酒店(虹桥店)」）或已知 GCJ-02 坐标直接写 `loc`；禁止只写「酒店」「车站」；写明 `loc` 坐标系口径（见第 1 条）。字段表补 `loc` 与 `amap_poi`/`coord` 来源。

## 单测新增（`tests/test_plan_review.py`，仍离线注入假函数）

- `loc` 直填：断言 geocode 未被调用、分段来源 `coord`、用时正常计入；非法格式（如 `"121.47"`、`"121.47,31.23,5"`）判 error。
- 非泛称 geocode 失败 + 假 POI 命中「上海站」→ 来源 `amap_poi`、不再 unverified。
- 「酒店」「酒店 附近」「火车站周边」无 loc → 出现泛称 warning，且不触发 POI 回退（`search_fn` 未被调用）。
- **`如家酒店`、`全季酒店`、`虹桥火车站` 不得判为泛称**（子串匹配回归钉子：这三个名字 geocode 失败时允许走 POI 回退、且不产生泛称 warning）。
- 泛称 + geocode 失败 → 仍 `unverified`，原有放行规则不变。

## 真实高德冒烟

把 `pass.json` 的 `start` 改「全季酒店(上海人民广场店)」、`end` 改「上海虹桥站」（或补 `loc`）重跑，`unverified_segments` 期望 0、首末段有实算分钟数；原 fixture 保留作泛称样例。

## 工时与文件集

约 0.5 天；文件：`tools/plan_review.py`、`tests/test_plan_review.py`、`SKILL.md`、`reference.md`（`amap_client.py` 已有 `search_poi`，不用改）。与 T3 文件集不交叠，可并行。
