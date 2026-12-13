# 会员空间平台 · CRM 会籍：日期与档位校验、状态派生、人工状态操作（S2-CRM-019）

本仓库是【S2-CRM-019】的交付件：会籍的字段校验、状态派生纯函数、人工状态操作接口
（`POST /api/crm/memberships/{id}/status`），以及参数化单元测试与接口测试。

仓库：<https://github.com/laisy25/clawhunt-2816-crm-membership>

```
crm/validation/membership.py   校验规则（日期区间、1 天–60 个月、档位席位、年费、合同归属）；重导出 derive_membership_status
crm/domain/status.py           derive_membership_status 纯函数 + 各状态允许动作表
crm/services/membership_service.py  创建 / 改期 / 人工动作（写审计）
crm/api/memberships.py         5 个接口（创建 / 详情 / 改期 / 人工状态 / 状态日志）
crm/models.py                  companies / contracts / crm_memberships / crm_membership_status_logs
crm/errors.py                  业务错误码 + 框架层错误的统一 JSON 信封
migrations/versions/0001_crm_memberships.py   Alembic 初始迁移
scripts/migration_check.py     PostgreSQL 16 真库上的 Alembic 三步迁移（upgrade / downgrade / upgrade）
scripts/http_demo.py           起 uvicorn + 真 PG，按四条验收场景发真实 HTTP 请求
scripts/pg_check.py            PostgreSQL 16 真库校验（SQL 派生 vs Python 派生、库层约束）
scripts/oracle_check.py        任意输入 + 标准答案对账（随机创建/改期/人工动作）
tests/                         174 条 pytest（派生、校验、接口、人工动作、鲁棒性矩阵、DDL 自检、标准答案对账）
tests/test_hardening.py        鲁棒性矩阵：任何输入都不 500、缺数据范围失败关闭、统一信封、UTC 时间戳
tests/oracle.py                独立标准答案（不 import crm.*，按工单文字重算）
evidence/                      tests.txt、migration.txt、http-demo.txt、postgres-check.txt、oracle*.txt
```

## 运行

```bash
pip install -r requirements.txt -r requirements-dev.txt

# 测试（SQLite，每用例独立库；不依赖 Docker / PG / Redis）
python -m pytest                         # 174 passed，退出码 0
python scripts/run_tests.py              # 同上，并把原始输出写 evidence/tests.txt
python -m pytest -q tests/test_derive_status.py   # 只跑派生用例

# 任意输入 + 标准答案对账（随机输入，逐条比对；--sensitivity 证明对账非空跑）
python scripts/oracle_check.py --rounds 200 --seed 20261213
python scripts/oracle_check.py --rounds 200 --seed 20261213 --sensitivity

# 本地起服务（表结构可直接 create_all；var/ 在 .gitignore 里，全新 clone 需先建目录）
mkdir -p var
CRM_DATABASE_URL=sqlite:///./var/local.db CRM_AUTO_CREATE_SCHEMA=true \
  uvicorn app.main:create_app --factory --port 8000

# 生产迁移（PG 16）：起一次真实集群，跑 upgrade head / downgrade base / upgrade head 三步
CRM_PG_BIN=/path/to/pgsql/bin python scripts/migration_check.py   # 结果写 evidence/migration.txt
CRM_DATABASE_URL=postgresql+psycopg://crm_app@db:5432/member_space alembic upgrade head
# 迁移与 ORM 模型零漂移（需先 upgrade head）：期望输出 "No new upgrade operations detected."
CRM_DATABASE_URL=postgresql+psycopg://crm_app@db:5432/member_space python -m alembic check

# 真实 HTTP 演示（先起 uvicorn，再跑）
CRM_DATABASE_URL=postgresql+psycopg://crm_app@db:5432/member_space \
CRM_DEMO_BASE_URL=http://<uvicorn-host>:<port> python scripts/http_demo.py   # 结果写 evidence/http-demo.txt

# 真库口径校验（本机 PostgreSQL 16 二进制，沙箱禁监听时用单用户后端）
CRM_PG_BIN=/path/to/pgsql/bin python scripts/pg_check.py   # 结果写 evidence/postgres-check.txt
```

## 环境变量（配置与密钥只从环境变量读取）

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `CRM_DATABASE_URL` | `postgresql+psycopg://crm_app@localhost:5432/member_space` | 数据库连接串；测试用 SQLite |
| `CRM_MEMBERSHIP_EXPIRING_DAYS` | `30` | 距 `end_date` 不超过 N 天为 `expiring`；1–365，非法值启动失败 |
| `CRM_REDIS_URL` | `redis://localhost:6379/0` | 预留（本单未用缓存） |
| `CRM_IAM_MODE` | `stub` | `stub` 信任网关注入身份头，接 IAM 后只改 `crm/deps.py:get_principal` |
| `CRM_AUTO_CREATE_SCHEMA` | `false` | 仅本地方便；生产走 Alembic |

## 状态图

```mermaid
stateDiagram-v2
    [*] --> pending: 创建/改期，today < start_date
    [*] --> active: 创建/改期，start_date ≤ today < end_date-30
    [*] --> expiring: 创建/改期，end_date-30 ≤ today ≤ end_date
    [*] --> expired: 创建/改期，today > end_date
    pending --> active: 日终批量刷新（日期推进）
    active --> expiring: 距 end_date ≤ N 天
    expiring --> expired: today > end_date
    active --> suspended: suspend（人工）
    expiring --> suspended: suspend（人工）
    suspended --> active: resume 后重新派生
    suspended --> expiring: resume 后重新派生
    suspended --> expired: resume 后重新派生
    suspended --> pending: resume 后重新派生（改期到未来）
    pending --> terminated: terminate（人工，reason 必填）
    active --> terminated: terminate（人工）
    expiring --> terminated: terminate（人工）
    suspended --> terminated: terminate（人工）
    expired --> [*]: 不允许任何人工操作（409）
    terminated --> [*]: 不允许任何人工操作（409）
```

判定顺序即工单文字顺序：**terminated / suspended 人工状态优先**（原样返回）→ `today < start_date`
为 `pending` → `today > end_date` 为 `expired` → 距 `end_date ≤ N` 天为 `expiring` → 其余 `active`。
`end_date` 当天仍算 `expiring`，次日才 `expired`。

## 校验规则（`crm/validation/membership.py`）

| 规则 | 判定 | 422 code |
| --- | --- | --- |
| 日期区间 | `start_date ≤ end_date` | `CRM_MEMBERSHIP_DATE_RANGE` |
| 期限 | 1 天 ≤ 期限 ≤ 60 个月（含首尾；月末夹取，2/29 起算到 2/28 为满 60 个月） | `CRM_MEMBERSHIP_TERM_RANGE` |
| 档位席位 | standard/premium/strategic：`seat_count ≥ 1`；flex：允许 0；任何档位不得为负 | `CRM_MEMBERSHIP_SEAT_COUNT` |
| 年费 | `annual_fee_fen` 为非负整数（分，拒绝 bool/小数/字符串） | `CRM_MEMBERSHIP_FEE_INVALID` |
| 合同 | `contract_id` 为空跳过；非空时合同须属同一企业且 status 为 `draft`/`active` | `CRM_MEMBERSHIP_CONTRACT_MISMATCH` |

创建与改期都会**立即**调用 `derive_membership_status` 回写 `status`，不依赖定时任务。

### 日期与区间语义（边界写死在这里，也有用例锁住）

- 会籍日期是**闭区间** `[start_date, end_date]`：`end_date` 当天仍在期内，
  当天开始当天结束算 1 天期限；`start_date > end_date` 一律 422。
- 「距 `end_date` 不超过 N 天」含当天：`end_date - today == N` 是 `expiring`，
  `N + 1` 是 `active`；`today > end_date` 才是 `expired`（`end_date` 次日）。
- 排期/场地占用/合同重叠这类判定必须用**左闭右开**：用
  `crm.validation.membership.to_half_open(start, end)` 换算成 `[start, end+1)`，
  否则相邻会籍的边界日会被重复计入。本单未提供重叠接口，但换算函数与用例已就位
  （`tests/test_hardening.py::test_half_open_conversion_avoids_double_counting_boundary_day`）。
- 日历两端不越界：`date.min` / `date.max` 附近的会籍不抛 `OverflowError`，
  60 个月窗口越界时钳到 `date.max`（`term_bounds`）。

## 统一错误信封与失败关闭

所有失败响应都是同一个 JSON 形状，前端只按 `code` 分支：

```json
{"code": "CRM_MEMBERSHIP_SEAT_COUNT", "message": "该档位下 seat_count 不合法…",
 "details": {"tier": "standard", "seat_count": 0}}
```

| 场景 | HTTP | `code` |
| --- | --- | --- |
| 缺 / 非法 `X-Org-Id`、`X-User-Id` | 401 | `CRM_UNAUTHENTICATED` |
| 缺权限码 | 403 | `CRM_PERMISSION_DENIED` |
| 会籍不存在（含跨 org、软删除） | 404 | `CRM_MEMBERSHIP_NOT_FOUND` |
| 企业不存在（含跨 org、软删除） | 404 | `CRM_COMPANY_NOT_FOUND` |
| 未知路由 / 方法不允许 | 404 / 405 | `CRM_HTTP_NOT_FOUND` / `CRM_HTTP_METHOD_NOT_ALLOWED` |
| 字段校验失败（含 null、类型错） | 422 | `CRM_VALIDATION_ERROR`（`errors[]` 逐字段） |
| 业务校验失败 | 422 | `CRM_MEMBERSHIP_DATE_RANGE` / `TERM_RANGE` / `SEAT_COUNT` / `FEE_INVALID` / `CONTRACT_MISMATCH` / `REASON_REQUIRED` / `REASON_INVALID` |
| 非法人工动作 | 409 | `CRM_MEMBERSHIP_INVALID_ACTION`（`details.allowed_actions`） |
| 未预期异常 | 500 | `CRM_INTERNAL_ERROR`（不含堆栈） |
| 库层约束最后防线 | 422 | `CRM_MEMBERSHIP_CONSTRAINT_VIOLATION` |

**任何输入都不许 500**：`tests/test_hardening.py` 用一张参数化矩阵锁住
null 字段、超 BIGINT 整数（`2**63` / `2**80`）、超长 header（20 KB `X-Permissions`）、
日历两端日期（`0001-01-01` / `9999-12-31`）、含 NUL 的查询串与路径、畸形 JSON、
非对象 JSON、错误 `Content-Type`、非法 UUID——全部落 4xx 或正常 200/201，没有 500。
**缺数据范围必须失败关闭**：五个接口在缺 `X-Org-Id` 时一律 401，`org_id` 只取登录上下文；
拿别的 org 头读本 org 记录返回 404，不泄露存在性。
**时间戳统一 UTC**：`created_at` / `updated_at` / `status_changed_at` / `suspended_at` /
`terminated_at` 全部以 `Z` 结尾的 UTC 输出（`2026-12-13T15:14:55.003267Z`）。
**写接口显式提交**：创建 / 改期 / 人工动作在 service 完成后由路由 `session.commit()`，
失败由会话依赖统一 `rollback()`，不留半提交。

## 人工状态操作矩阵

| 当前状态 | suspend | resume | terminate |
| --- | --- | --- | --- |
| pending | 409 | 409 | ✅（reason 必填） |
| active | ✅ | 409 | ✅ |
| expiring | ✅ | 409 | ✅ |
| suspended | 409 | ✅（按当天重新派生） | ✅ |
| expired | 409 | 409 | 409 |
| terminated | 409 | 409 | 409 |

409 响应体固定带 `details.current_status` 与 `details.allowed_actions`（当前允许的动作，升序固定）：

```json
{"code": "CRM_MEMBERSHIP_INVALID_ACTION", "message": "当前状态不允许该操作",
 "details": {"current_status": "expired", "allowed_actions": []}}
```

`terminate` 未填 `reason` 返回 422 `CRM_MEMBERSHIP_REASON_REQUIRED`；成功时写
`terminated_at`（`effective_date` 当天 00:00:00Z，缺省取业务「今天」）与 `terminate_reason`，
并追加一条审计（`crm_membership_status_logs`）。

## 接口

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/crm/memberships` | `crm.membership.write` | 创建；校验 + 立即派生，201 |
| GET | `/api/crm/memberships/{id}` | `crm.membership.read` | 详情（跨 org 404） |
| PATCH | `/api/crm/memberships/{id}` | `crm.membership.write` | 修改；改期后立即重新派生 |
| POST | `/api/crm/memberships/{id}/status` | `crm.membership.status` | `{action, reason, effective_date}` |
| GET | `/api/crm/memberships/{id}/status-logs` | `crm.membership.read` | 人工操作时间线 |

身份由网关注入头承载（`X-User-Id` / `X-Org-Id` / `X-Site-Id` / `X-Permissions`），
缺失返回 401，缺权限返回 403；`org_id` 一律取自登录上下文，不接受客户端自报。

## 对接点（其他工单未就绪的部分）

- **企业主数据**：本单读 `companies` 表做归属校验（桩）；生产改为 CRM 企业接口，接点
  `crm/services/membership_service.py:_get_company`。
- **合同**：本单读 `contracts` 表（`company_id`、`status`），合同审批单由合同工单维护；
  状态值约定 `draft` / `active` 可挂会籍，其余一律 422。
- **日终批量刷新**：由调度单按 `org_id` 分批调用同一纯函数
  `derive_membership_status(row, today, expiring_days=settings.expiring_days)`，SQL 等价写法见
  `scripts/pg_check.py:batch_refresh_sql`；接口与批量刷新共用同一阈值，不各写一套。
- **IAM/权限**：只替换 `get_principal`，权限码已按 `crm.membership.*` 约定。

## 测试与证据

- `evidence/tests.txt`：`python -m pytest` 原样输出，**174 passed**，退出码 0。
  其中 `tests/test_schema.py` 在 DDL 层锁住 create_all 与 Alembic 迁移两条建表路径的枚举列宽度一致
  （`VARCHAR(16)`），因此 `alembic check` 为零漂移。
  其中派生边界参数化 15 组（start 当天、end 当天、end 前第 30/31 天、人工状态优先、环境变量 N=7 等），
  另有 `tests/test_hardening.py` 58 条鲁棒性/失败关闭/信封/UTC 用例。
- `evidence/migration.txt`：PostgreSQL **16** 真集群上的 Alembic 三步迁移，逐步退出码
  `[0, 0, 0]`（upgrade head → downgrade base → upgrade head），迁移后 4 张业务表齐全、
  2 个多租户组合索引存在、`alembic_version = 2816a1_memberships`；4 类非法行
  （日期倒挂、负年费、非法 tier、非法 status）被 PostgreSQL 的 CHECK 约束拒绝。
- `evidence/http-demo.txt`：起 uvicorn + 真 PG 后按四条验收场景发真实 HTTP 请求
  （flex 0 席位保存、standard/premium/strategic 0 席位 422、四个日期边界派生、
  suspend→resume 重派生、expired terminate 409、404/405/401 信封、超 BIGINT 422、
  日历上界 201、UTC `Z` 时间戳），全部符合预期。
- `evidence/postgres-check.txt`：PostgreSQL **16** 单用户后端跑 Alembic 迁移 SQL（22 条语句），
  10 组派生结果 SQL 与 Python 逐行 `MATCH`，4 条非法行分别被
  `ck_crm_memberships_date_range` / `..._fee_non_negative` / `membership_tier` / `membership_status`
  拒绝；批量刷新 UPDATE 后 5 条样例状态与纯函数一致。
- `evidence/oracle.txt`：`python scripts/oracle_check.py --rounds 200 --seed 20261213` 的随机对账
  （纯函数 400 轮、接口创建 200 轮、人工动作链逐条比对），不一致 0、退出码 0。
- `evidence/oracle-sensitivity.txt`：把标准答案故意改错（窗口 +1 天、flex 当固定档）后对账报偏差，
  证明对账不是空跑。
- 本机无 Docker/CI，故未提供容器与流水线记录；测试与真库校验均可在任意装 Python 3.11+ 的机器复跑。

## 设计说明

- **并发**：状态变更是单行 `UPDATE`，PostgreSQL 行锁保证写提交串行；但准入判断在读取侧
  （未加 `SELECT … FOR UPDATE`、也未加版本号），同一会籍的并发人工动作以**最后提交为准**，
  审计表保留全部动作。改期与人工动作都写 `status_changed_at`/`updated_at`，便于排查覆盖顺序。
- **审计**：人工动作只追加 `crm_membership_status_logs`，不覆盖历史；`terminate_reason`
  同时冗余在会籍行上，列表页不必联表。
- **软删除与租户**：所有查询固定 `org_id + deleted_at IS NULL`，跨租户一律 404。
- **不含**：会籍审批流、续费/账单、合同审批、企业主数据维护、小程序会员端、报表与驾驶舱；
  日终调度的触发与重试属调度单，本单只提供纯函数与 SQL 等价口径。
