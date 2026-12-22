# Tasks: Issue #3

- [x] T1 文档：`docs/issue-3/spec.md`、`plan.md`、`task.md`，Issue 评论告知方案
- [x] T2 配置：`config/travel_reference.json`（杭州/广州等城市参考价）、`config/travel_sources.json`、`.env.example` 增加 `TRAVEL_*`
- [x] T3 providers：`scripts/travel_providers.py`（外部查询、超时重试、缓存、参考价降级、时效标注）
- [x] T4 providers 测试（RED→GREEN）：`tests/test_travel_providers.py`
- [x] T5 planner：`scripts/travel_planner.py`（解析、行程生成、recalculate、预算汇总、文本摘要、CLI）
- [x] T6 planner 测试（RED→GREEN）：`tests/test_travel_planner.py`（示例 5 天杭州、超支、降级、编辑重算）
- [x] T7 web：`scripts/travel_web.py`（本地服务、页面、/api/generate、/api/itinerary、/api/itinerary/edit、重算）
- [x] T8 web 测试（RED→GREEN）：`tests/test_travel_web.py`（真实本地端口端到端）
- [x] T9 技能：`skill/SKILL.md` 增加旅行规划触发与使用说明；README 简要入口
- [x] T10 自审查（五轴）→ 修复 → 全量测试通过（96 tests OK）
- [x] T11 建 PR（#5）、Issue 评论（7942573143）、A2A QA（seq 299633）
- [x] T12 一次性命令验证（后台 Web + curl 生成/编辑/删除/改价 + kill：首页 200，5 天行程 total=10470/预算 5000 超支 5470，新增 90 后 10560，删除恢复 10470，改价后 manual 标注生效）

验收对应：
- 示例 5 天杭州行程 → T3/T5/T6
- 交通/酒店/门票/预算汇总与超支提示 → T5/T6
- 实时/参考、来源、时间标注 → T3/T4/T5
- 外部不可用降级不崩溃 → T3/T4/T6
- Web 展示 + 手动编辑实时重算 → T7/T8/T12
- 现有测试通过 + 新测试覆盖 → T4/T6/T8/T10
