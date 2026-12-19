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
scripts/pg_test_run.py         起临时 PostgreSQL 16 集群 + 建测试库 + 跑全量 pytest（本轮返工：全量用例跑在真 PG16 上）
scripts/run_tests.py           跑 pytest 并落盘原始日志（--out；头部写明本次后端）
scripts/http_demo.py           起 uvicorn + 真 PG，按四条验收场景发真实 HTTP 请求
scripts/pg_check.py            PostgreSQL 16 真库校验（SQL 派生 vs Python 派生、库层约束）
scripts/oracle_check.py        任意输入 + 标准答案对账（随机创建/改期/人工动作）
tests/                         177 条 pytest（派生、校验、接口、人工动作、鲁棒性矩阵、DDL 自检、标准答案对账、后端契约）
tests/conftest.py              后端切换：未设置 CRM_TEST_DATABASE_URL → 临时 SQLite 回退；设置后 → 真 PG16 + Alembic 迁移
tests/test_backend.py          后端契约 + AC2–AC4 落库验证（PG16 模式下直接查 PG 版本与库表行数自证）
tests/test_hardening.py        鲁棒性矩阵：任何输入都不 500、缺数据范围失败关闭、统一信封、UTC 时间戳
tests/oracle.py                独立标准答案（不 import crm.*，按工单文字重算）
evidence/                      tests.txt（PG16 全量）、tests-sqlite.txt（SQLite 回退）、migration.txt、http-demo.txt、postgres-check.txt、oracle*.txt
```

## 运行

```bash
pip install -r requirements.txt -r requirements-dev.txt

# ── 全量测试跑在真实 PostgreSQL 16 上（本轮返工；交付日志 evidence/tests.txt 即此命令产出）──
# 起临时 PG16 集群 → 建专用测试库 → pytest 会话内执行 Alembic `upgrade head` → 跑全部 177 条用例 → 停集群清理
CRM_PG_BIN=/path/to/pgsql/bin python scripts/pg_test_run.py        # 177 passed；日志写 evidence/tests.txt
# 或指定已有专用测试库直接跑（⚠️ 会 TRUNCATE 4 张业务表，只能指向专用测试库）：
CRM_TEST_DATABASE_URL=postgresql+psycopg://user@host:5432/crm2816_test python -m pytest   # 177 passed
CRM_TEST_DATABASE_URL=postgresql+psycopg://user@host:5432/crm2816_test \
  python scripts/run_tests.py --out evidence/tests-postgres16.txt

# ── SQLite 回退（未设置 CRM_TEST_DATABASE_URL 时；无需 Docker / PG / Redis）──
python -m pytest                         # 177 passed，每用例独立临时库
python scripts/run_tests.py --out evidence/tests-sqlite.txt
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

# 真库口径校验（本机 PostgreSQL 16 二进制，不占端口跑单用户后端）
CRM_PG_BIN=/path/to/pgsql/bin python scripts/pg_check.py   # 结果写 evidence/postgres-check.txt
```

## 测试后端：PostgreSQL 16 全量 / SQLite 回退

`tests/conftest.py` 只由环境变量决定后端，用例本身不感知：

| 环境 | 行为 |
| --- | --- |
| 设置 `CRM_TEST_DATABASE_URL`（`postgresql+psycopg://...` 或 `postgresql://...`） | **全量 177 条**跑在真实 PostgreSQL 16 上：pytest 会话启动先执行 `alembic upgrade head`，核对 `alembic_version = 2816a1_memberships` 且 `server_version_num` 属 PG 16；每个用例开始前 `TRUNCATE` 4 张业务表再播种（⚠️ 请指向专用测试库）。AC2–AC4 的接口测试同样落在这套 PG 表上 |
| 未设置（默认） | SQLite 回退：每用例一个临时文件库，`create_all` 建表；不依赖 Docker / PG / Redis |

- 实际后端会写进 pytest 头部与终端摘要（`crm-test-backend: PostgreSQL 16 真服务器 ... | alembic upgrade head -> 2816a1_memberships`），
  `evidence/tests.txt` 原始日志即可自证；`tests/test_backend.py` 再断言「设置了 `CRM_TEST_DATABASE_URL` 就必须真跑在 PG16
  上」，并直接查 PG 版本与 AC2–AC4 的落库行数/审计条数。
- `CRM_DATABASE_URL`（生产/本地起服务用）不会被测试当作测试库；若它指向 PostgreSQL 而 `CRM_TEST_DATABASE_URL`
  未设置，会话头会打印 `crm-test-warning`，避免误以为跑在 PG 上。
- 连不上测试库时 `5s` 内快速失败（`ERROR: 连不上 PostgreSQL 测试库...`，退出码 4），不会卡在 libpq 默认超时。

## 环境变量（配置与密钥只从环境变量读取）

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `CRM_DATABASE_URL` | `postgresql+psycopg://crm_app@localhost:5432/member_space` | 应用数据库连接串（本地起服务 / Alembic 迁移） |
| `CRM_TEST_DATABASE_URL` | 未设置 | **测试专用**：设置后全量 pytest 跑在真实 PG16 上（会话内 `alembic upgrade head` + 每用例 `TRUNCATE`）；未设置则回退临时 SQLite。⚠️ 该库 4 张业务表会被清空，只指向专用测试库 |
| `CRM_PG_BIN` | 自动探测 `C:\pg16\pgsql\bin` 等 | PostgreSQL 16 的 bin 目录（`migration_check.py` / `pg_test_run.py` / `pg_check.py` 用） |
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

- `evidence/tests.txt`（**本轮返工重点**）：`CRM_PG_BIN=/path/to/pgsql/bin python scripts/pg_test_run.py`
  的原始输出——在临时 **PostgreSQL 16.2** 真集群（`127.0.0.1:55437/crm2816_test`）上跑**全量**用例：
  pytest 会话启动执行 `alembic upgrade head`，`crm-test-backend: PostgreSQL 16 真服务器 ... | alembic upgrade head -> 2816a1_memberships`，
  末行 `====================== 177 passed, 2 warnings in 28.34s =======================`，退出码 0。
  覆盖 AC1–AC4 的单元/接口测试、`tests/test_hardening.py` 58 条鲁棒性/失败关闭/信封/UTC 用例、
  `tests/test_backend.py` 3 条后端契约/落库自证用例。
- `evidence/tests-sqlite.txt`：未设置 `CRM_TEST_DATABASE_URL` 时的 SQLite 回退全量输出
  （`python scripts/run_tests.py --out evidence/tests-sqlite.txt`），
  末行 `====================== 177 passed, 2 warnings in 18.25s =======================`，退出码 0。
- `tests/test_backend.py`：断言「设置了 `CRM_TEST_DATABASE_URL` 就必须真跑在 PG16 上」，
  在 PG 模式直接查 `select version()` / `server_version_num` / `alembic_version`，并核对 AC2
  （suspend→resume 重派生 + 2 条审计）、AC3（expired terminate 409 且行仍 expired、无审计）、
  AC4（flex 0 席位 201、standard 0 席位 422 不落库）的库表行数；SQLite 回退时断言对应 SQLite 契约。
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
