# Plan: Issue #3 — 旅行规划能力实现方案

## 1. 模块依赖图（自底向上实现）

```
config/travel_reference.json + config/travel_sources.json + .env.example
                 │
                 ▼
scripts/travel_providers.py（外部查询 + 缓存 + 降级参考价 + 时效标注）
                 │
                 ▼
scripts/travel_planner.py（输入解析 + 行程生成 + recalculate + 预算汇总 + CLI）
                 │
                 ▼
scripts/travel_web.py（本地 HTTP 服务 + 页面 + /api 编辑/重算）
                 │
                 ▼
skill/SKILL.md（触发说明） + tests/test_travel_*.py
```

既有 `scripts/activity_rules.py`、`send_sms.py` 等与 `data/activities.json` 不修改。

## 2. 关键设计决策

| 决策 | 选择 | 理由 |
|------|------|------|
| 外部数据源 | 可配置 JSON HTTP 适配器（默认关闭，免配置即降级） | 免密钥/密钥可配置；不假设不存在的稳定公开 API |
| 降级 | `price_type=reference` + `source` + `fetched_at` + `note` 记录原因 | 满足标注与不崩溃 |
| 缓存 | 内存字典，key=provider+参数，TTL 可配 | 避免重复请求；测试可注入时钟 |
| 房型计价 | `rooms=ceil(people/2)`，住宿按“间/晚”逐夜列项 | 按人数/晚数计算，便于页面手动调整 |
| 行程节奏 | 首日 1 个景点、中间日 2 个、末日 1 个，餐饮按早/午/晚 | 示例 5 天共 8 个景点，杭州参考库覆盖 |
| 交通选择 | 优先高铁二等座（有则选），无则取最便宜非巴士 | 示例输出可读；备选方案写入 note |
| 预算 | 汇总分五类：交通/住宿/门票/餐饮/其他；超支输出金额与建议 | 对应验收 |
| Web | 标准库 `ThreadingHTTPServer` + 内嵌单页（原生 JS） | 零依赖、本地启动、无登录 |
| 编辑重算 | 所有写操作后调用 `recalculate(itinerary)` | 服务端为唯一金额真相，页面同步显示 |

## 3. 行程生成规则

- 输入解析 `parse_request(text)`：正则提取「目前在/从…出发」「要去…玩」「N 天」「预算 N 元」「N 人」，返回结构化字典。
- 住宿：`nights = max(days-1, 0)`；酒店按每间每晚价格升序取中位（≥3 家取 `sorted[len//2]`，否则最便宜）；每夜一条 item（category=lodging，unit=间/晚，quantity=rooms）。
- 交通：`get_transport(origin, destination)` 选项 → 去程/返程各一条（category=transport，unit=人，quantity=people）。
- 门票：`get_attractions(destination)` 按节奏分配到各日（category=tickets，unit=人，quantity=people，带 `hours` 开放信息；免费景点 unit_price=0）。
- 餐饮：每人每餐参考价（早 15/午 45/晚 65，可在参考配置调整）；首日无早餐、末日无晚餐；每餐带当地美食建议。
- 市内交通：每日一条（category=transport，unit=人，quantity=people，unit_price=每人每日）。
- 其他：默认 0（可通过页面新增类别为「其他」的自定义项）。

## 4. 主要风险与缓解

| 风险 | 缓解 |
|------|------|
| 外部接口超时拖慢生成 | 默认 `enabled=false`；启用后 timeout+retries 上限，失败立即降级 |
| 测试依赖网络/时间 | 注入 `fetch_json`/`clock`；Web 用真实本地随机端口；时间只做存在/范围断言 |
| 既有功能回归 | 不触碰既有文件逻辑；全量 `unittest discover` 回归 |
| 页面编辑状态丢失 | 服务端保存单份当前行程（带锁），每次编辑返回完整重算结果 |

## 5. 提交拆分（原子提交）

1. `docs(issue-3): 新增需求文档与实现方案`（spec/plan/task）
2. `feat(issue-3): 新增旅行数据源适配层与参考价配置`（providers + config + .env + tests）
3. `feat(issue-3): 新增行程规划与预算汇总引擎`（planner + tests）
4. `feat(issue-3): 新增本地 Web 行程展示与实时重算服务`（web + tests + skill 触发说明）