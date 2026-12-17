# 天气链（get_weather）+ 行程时间账校验（plan_review）— 2026-12-18

> 权威口径：`docs/任务书-2026-12-18-天气链与plan-review.md`（下文 tickets 由任务书 T1/T2 原文搬运；有出入以任务书为准）。
> 项目约定：`AGENTS.md`；流程覆盖：`docs/agents/overrides.md`；质量闸门口径：`references/trip-quality-gates.md`。

## 票表（01→02 已验收；03=T4 后续票，独立可做）

| 文件 | 内容 | Blocked by | 文件集 |
|---|---|---|---|
| `issues/01-weather-chain.md` | `sources_registry.get_weather` + helper 唯一天气入口 + 删 `weather_client.py`/旧 key + 文档同步 | None | `tools/sources_registry.py`、`scripts/helper.py`、`tools/weather_client.py`(删)、`tools/config.py`、`tools/tool_types.py`、`.gitignore`、`reference.md`、`README.md`、`README-HERMES.md`、`INSTALL.md`、`SKILL.md` |
| `issues/02-plan-review.md` | `tools/plan_review.py` 行程时间账校验（高德实算）+ 单测/fixtures + 文档 | 01 | `tools/plan_review.py`(新)、`tests/test_plan_review.py`(新)、`tests/fixtures/plan_review/*.json`(新)、`SKILL.md`、`reference.md`、`README-HERMES.md` |
| `issues/03-plan-review-resolve.md` | plan_review 名称/坐标解析增强：`loc` 直填（GCJ-02）/ POI 搜索回退 / 泛称检测（归一化精确匹配）+ 单测 + 文档 | None（T2 已合并在 main） | `tools/plan_review.py`、`tests/test_plan_review.py`、`SKILL.md`、`reference.md` |

## 公共前提（任务书 §0）

- 仓库（skill 正本，Hermes 通过 `~/.hermes/skills/travel-skill` 软链到此处）：
  `/home/myx/.config/magpie/library/skills/travel-skill`
- 基线注意：当前工作区有**未提交改动**（`README-HERMES.md`、`SKILL.md`、`tools/sources_registry.py` 已修改；`tools/booking_timeline.py` 未跟踪）。
  **不得 reset / checkout / revert 这些文件**；基线提交 SHA 由派工消息给出，从该 SHA 新建分支开工。
- 只能用 Python 标准库（urllib / json / argparse / math / unittest 等），**不得新增第三方依赖**。
- 不 push、不开 PR、不关 issue；做完在本地分支提交，等验收。
- 密钥只从环境变量 / `~/.hermes/.env` 读取；不得把 key 值、内网地址写进代码、日志、文档、提交。
- 新代码中文注释写「为什么 / 边界条件」，不复述代码；不改与本票无关的文件。
- 不做 E2E/Playwright 类重依赖测试。

## 交付与验收口径（任务书）

- 两张票分别提交（各自 commit），提交信息中文写清改了什么；贴回：命令、退出码、测试输出尾部、提交 SHA。
- 验收默认 NEEDS WORK；跨票接缝（helper 天气入口、`grep` 清零、三个 fixture 的实际 stdout/exit code）由 @coder 重跑。
- 越界改文件、新增依赖、push/PR/关 issue → 直接退回。

## 不在本期

- 任务书 `T3`（租房地图「叙事纸色」视觉）属于 `~/.hermes/skills/life/rental-search` 另一个目录，已单独完成（rental-search 仓 main 7eb0e1d）。
- 任务书 `T4` 已拆为 `issues/03-plan-review-resolve.md`（本目录）。
