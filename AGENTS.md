# AGENTS.md — travel-skill（Hermes 本地适配版）

> 正本：`/home/myx/.config/magpie/library/skills/travel-skill`；`~/.hermes/skills/travel-skill` 是它的软链，合并进 `main` 即生效。
> 本期口径：`docs/任务书-2026-12-18-天气链与plan-review.md`；工单在 `.scratch/weather-plan-review/`。

## 开发约定（给实现 ticket 的 agent）

- 代码根是你被指派的 worktree（`/home/myx/Projects/wt-travel-skill-NN`），所有命令先进入这个目录。不要改主仓库 `/home/myx/.config/magpie/library/skills/travel-skill`，不要动别的 worktree。
- 提交只做在你所在的 ticket 分支上。不要 push，不要合并到 `main` 或别的分支，不要开 PR；不要改 `.scratch/` 下的工单文件（Status 与验收评论由统筹者写）。
- 只用 Python 标准库（urllib / json / argparse / math / unittest 等）。不新增第三方依赖，不装系统包，不碰 `~/.hermes`、`~/.omp`（`~/.hermes/.env` 只读）。
- 密钥只在环境变量 / `~/.hermes/.env` 里读；key 值、内网地址不得写进代码、日志、文档、提交。`tools/sources_registry.py` 的 `_load_env_fallback()` 会自动把 `~/.hermes/.env` 灌进 `os.environ`（`setdefault`，不覆盖已有值，所以 `env QWEATHER_KEY= ...` 能模拟缺 key）。
- 中文注释写「为什么 / 边界条件」，不复述代码；不改与本票无关的上游英文注释。
- 只改 ticket 里「文件集（只允许改这些）」列出的文件；越界改文件即退回。不要顺手改 `tools/booking_timeline.py` 这类相邻脚本。
- 验收命令必须真跑，交付写清：命令、退出码、输出尾部、提交 SHA、日志路径（写到派工话给的 `.task/result-NN.md`）。没跑过的写「未验证」。
- 不做 E2E/Playwright 类重依赖测试；接口用命令行真实调用验证即可。
- 本机访问外网偶尔 SSL EOF/超时（open-meteo、GitHub 都会），重试一次即可；重试仍失败写进结果的「未验证」。
- 流程覆盖见 `docs/agents/overrides.md`：`implement-spec` 做到第 7 步整体 code-review 就停。

## Agent skills

### Issue tracker

Local markdown under `.scratch/<feature>/` (no remote; never `gh issue`). See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`, plus `done` for accepted tickets. See `docs/agents/triage-labels.md`.
