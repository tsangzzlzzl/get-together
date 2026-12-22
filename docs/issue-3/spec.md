# Spec: Issue #3 — 拓展成为旅行 agent 助手（旅行规划能力）

> 基于 Issue #3 评论中的官方 Spec 细化，作为实现与验收依据。

## 1. Objective

在「一路同行」既有（意图解析、四级活动匹配、加入/创建活动、定时提醒）能力之上，新增独立的**旅行规划**能力：

- 输入：出发地、目的地、天数、总预算、人数（可选出发日期）。
- 输出：逐日行程（景点/餐饮/交通/住宿及顺序）、交通方案与费用、酒店房型与价格（按人数/晚数）、景区门票与开放信息、预算汇总（交通/住宿/门票/餐饮/其他）及超支提示。
- 每项价格标注：**实时价 / 参考价 / 手动**、数据来源、获取时间。
- 提供本地 Web 页面展示行程，支持手动增删/调整每日项，并实时重算预算。
- 验收示例：「我目前在广州，要去杭州玩 5 天，预算 5000 元，人数 3 人」→ 生成完整 5 天杭州行程；预算按 3 人总预算 5000 元对比并提示超支。

不破坏既有脚本与 `data/activities.json`（只读不变）。

## 2. 技术栈与约束

- Python 3.10+，**仅标准库**（`urllib.request`、`http.server`、`json`、`threading`、`unittest`）。
- 外部数据源由开发调研选型：优先免密、密钥可配置（仅环境变量 `TRAVEL_*_API_KEY` 读取，禁止写入代码/仓库/日志）。
- 外部接口不可用/未配置/超时/返回异常时**降级为本地参考价**并标注「参考价/非实时」，不崩溃。

## 3. 项目结构

```
config/travel_reference.json   # 城市景点/酒店/餐饮/参考价数据（含杭州、广州等）
config/travel_sources.json     # 外部数据源配置模板（默认关闭，降级安全）
scripts/travel_providers.py    # 外部查询适配层：超时/重试/缓存/参考价降级/时效标注
scripts/travel_planner.py      # 输入解析、逐日行程生成、预算汇总与超支判断、文本摘要、CLI
scripts/travel_web.py          # 本地 Web 服务（页面 + 手动编辑/移动/增删 + 实时重算）
skill/SKILL.md                 # 增加旅行规划触发与使用说明（保留既有流程）
.env.example                   # 增加 TRAVEL_* 配置模板
tests/test_travel_*.py         # providers / planner / web 测试
docs/issue-3/                  # spec.md / plan.md / task.md
```

## 4. 命令

```bash
# 全部测试（纯标准库 unittest）
python3 -m unittest discover -s tests -v

# 生成示例行程（文本 / JSON）
python3 scripts/travel_planner.py "我目前在广州，要去杭州玩 5 天，预算 5000 元，人数 3 人"
python3 scripts/travel_planner.py "我目前在广州，要去杭州玩 5 天，预算 5000 元，人数 3 人" --json --start-date 2026-12-23

# 本地 Web 页面（前台常驻，仅本地启动；验证用一次性后台命令）
python3 scripts/travel_web.py --host 127.0.0.1 --port 8000
```

## 5. 数据模型

### 5.1 价格项（item）

```json
{
  "id": "d1-ticket-1",
  "category": "transport|lodging|tickets|food|other",
  "name": "去程高铁：G86 广州南→杭州东",
  "unit": "人",
  "unit_price": 720.0,
  "quantity": 3,
  "amount": 2160.0,
  "price_type": "live|reference|manual",
  "source": "内置参考价（config/travel_reference.json）",
  "fetched_at": "2026-12-22T16:00:00+08:00",
  "note": "约 6 小时",
  "hours": "07:00-18:00（仅门票项）"
}
```

- `amount = round(unit_price * quantity, 2)`，每次编辑后由 `recalculate()` 重算。
- 价格类型标签：`live`=实时价、`reference`=参考价（非实时）、`manual`=手动编辑。

### 5.2 行程（itinerary）

```json
{
  "trip": {"origin": "广州", "destination": "杭州", "days": 5, "budget": 5000.0, "people": 3, "start_date": "2026-12-23"},
  "days": [{"day": 1, "date": "2026-12-23", "title": "第1天 · 抵达杭州", "items": []}],
  "summary": {
    "by_category": {
      "transport": {"label": "交通", "amount": 0.0},
      "lodging": {"label": "住宿", "amount": 0.0},
      "tickets": {"label": "门票", "amount": 0.0},
      "food": {"label": "餐饮", "amount": 0.0},
      "other": {"label": "其他", "amount": 0.0}
    },
    "total": 0.0, "budget": 5000.0, "remaining": 0.0,
    "over_budget": true, "over_amount": 0.0, "per_person": 0.0,
    "price_breakdown": {"live": 0, "reference": 0, "manual": 0},
    "generated_at": "2026-12-22T16:00:00+08:00",
    "over_budget_tip": "超支 ... 元；可考虑 ..."
  },
  "warnings": ["..."]
}
```

## 6. 外部数据源契约（scripts/travel_providers.py）

`config/travel_sources.json` 为每个 provider 定义：`enabled`、`endpoint`、`api_key_env`、`requires_key`、`source_name`、`timeout_seconds`、`retries`；环境变量 `TRAVEL_<PROVIDER>_API_ENABLED/URL/KEY` 可覆盖。

- **hotel**: `GET {endpoint}?city=杭州` → `{"hotels":[{"name","room_type","price_per_room_night","rating","area"}]}`
- **attraction**: `GET {endpoint}?city=杭州` → `{"attractions":[{"name","ticket","hours","duration_hours"}]}`
- **transport**: `GET {endpoint}?origin=广州&destination=杭州` → `{"options":[{"name","mode","price_per_person","duration_minutes"}]}`

密钥存在时以 `Authorization: Bearer <key>` 发送。外部返回数据标注 `price_type=live`、`source=<source_name 或 endpoint host>`、`fetched_at=<获取时刻 ISO8601>`。

失败路径（未启用 / 缺地址 / 缺密钥 / 超时 / HTTP 错误 / 响应格式异常 / 空结果）统一降级到 `config/travel_reference.json`，标注 `price_type=reference` 并在 `note` 中记录降级原因；同一查询在 TTL 内命中内存缓存，不重复请求外部接口。

## 7. Web API（scripts/travel_web.py）

- `GET /`：本地单页（表单 + 逐日行程 + 预算汇总 + 编辑控件）。
- `POST /api/generate`：`{origin, destination, days, budget, people, start_date?}` → 生成并保存当前行程，返回 `{ok, itinerary}`。
- `GET /api/itinerary`：返回当前行程（未生成时 404）。
- `POST /api/itinerary/edit`：`{ops:[...]}` 或单条 op，支持：
  - `{"op":"add","day":N,"item":{name, category, unit_price, quantity, unit?}}`
  - `{"op":"update","item_id":"...","fields":{name?, category?, unit_price?, quantity?, unit?, note?}}`
  - `{"op":"delete","item_id":"..."}`
  - `{"op":"move","item_id":"...","day":N,"index":M}`
  返回重算后的完整行程（含 summary）。
- 校验失败返回 400 JSON `{ok:false,error}`；仅绑定本地地址，默认 127.0.0.1。

## 8. 测试策略

- 框架：标准库 `unittest`，`python3 -m unittest discover -s tests -v`。
- `tests/test_travel_providers.py`：参考价降级、缺密钥/未启用降级、外部 live 成功（注入 fetch）、超时/异常重试后降级、缓存 TTL 命中、按人数/晚数计价数据正确、密钥不落盘。
- `tests/test_travel_planner.py`：中文输入解析、示例 5 天杭州行程完整性（逐日条目、交通/住宿/门票/餐饮）、预算分类汇总与超支判断、每项时效/来源/时间字段、外部不可用降级不崩溃、手动编辑后重算。
- `tests/test_travel_web.py`：真实启动本地服务器（127.0.0.1:0 临时端口），GET 页面、POST 生成、增/改/删/移动后金额与 summary 重算、异常输入 400。
- 时间断言仅用范围/存在性校验（不比较毫秒级相等），不依赖真实网络。

## 9. Boundaries

- Always：测试全绿后提交；新模块与既有脚本解耦；密钥只经环境变量读取。
- Ask first：新增第三方依赖（本 Spec 不新增）；修改 `data/activities.json` 结构或匹配规则。
- Never：提交密钥/`.env`；改写既有意图解析/匹配/提醒逻辑；把外部接口失败变成 500 崩溃。

## 10. Success Criteria

1. 示例输入生成完整 5 天杭州逐日行程（景点/餐饮/交通/住宿及顺序）。
2. 输出交通、酒店（按人数/晚数）、门票与开放信息、预算分类汇总与超支提示。
3. 每项价格带 `price_type`/`source`/`fetched_at`，可区分实时/参考/手动；密钥仅环境变量。
4. 外部接口不可用或未配置密钥时降级参考价并标注，不崩溃。
5. 本地 Web 页面可展示，手动增删/调整每日项后实时重算预算。
6. 既有测试与新增测试全部通过；`data/activities.json` 不变。
7. 运行验证采用一次性命令（后台启动 + curl 验证 + kill）或交 sre 执行。