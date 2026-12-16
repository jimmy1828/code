# 能力码字典与角色授权矩阵

> 模块：`app/auth`　　版本：v1　　更新日期：2026-12-16
>
> 能力码是「资源:动作」二元组，唯一事实来源为主库 `casbin_rule` 策略表（迁移 0006 + 0007 种子）。
> 本文件是给人看的字典，代码侧白名单见 `app/auth/policy.py` 的 `CAPABILITIES`。

## 1. 判定链路

| 环节 | 位置 | 说明 |
| --- | --- | --- |
| 能力白名单 | `app/auth/policy.py::CAPABILITIES` | 未登记的组合一律拒绝，不接受 `*` 通配 |
| 策略存储 | 主库 `casbin_rule`（`ptype=p`, `v0=角色`, `v1=资源`, `v2=动作`） | 角色 → 能力，不含数据范围 |
| 服务端判定 | 各模块 service 层 `require_capability(...)` | 路由层只做参数校验与编排；判定在 service，违反红线 10 即打回 |
| 能力下发 | `GET /auth/me` 的 `capabilities` 字段 | 由 `capabilities_of()` 按当前角色实时计算 |
| 界面门禁 | 前端 `useAuthStore().can('资源:动作')` | 只管菜单、路由、按钮显隐，**不代表服务端放行** |
| 兜底 | `sys_admin` 在 `is_allowed` 中硬编码直通 | 策略表被误删也不会锁死系统 |

数据范围（本部门、本楼栋、授权单）属于 ABAC，**不进策略表**，只在 service 层结合 `Principal` 与 `auth_grant` 判定。

## 2. 能力码清单

| 能力码 | 资源 | 动作 | 语义 | 生效端点（示例） |
| --- | --- | --- | --- | --- |
| `person:read` | person | read | 查询人员主数据、人员详情、人脸特征状态、校验报告、对账 | `POST /api/v1/person/persons/query`、`GET /api/v1/person/persons/{person_id}`、`GET .../{person_id}/face`、`GET /api/v1/person/persons/validation`、`POST /api/v1/person/persons/reconcile` |
| `person:consent` | person | consent | 查询同意凭证（合规数据，与 `person:read` 分离） | `GET /api/v1/person/persons/{person_id}/consents` |
| `person:export` | person | export | 批量导出人员 CSV（另需导出授权单） | `POST /api/v1/person/persons/export` |
| `person:import` | person | import | 人员 CSV 导入、清洗（预览与落库）、源系统转换预览 | `POST /api/v1/person/persons/import`、`GET / POST /api/v1/person/persons/cleaning`、`POST /api/v1/person/persons/transform` |
| `access:read` | access | read | 查询通行流水（按人员 / 按门点） | `GET /api/v1/access/records/by-person/{person_id}`、`GET /api/v1/access/records/by-gate/{gate_id}` |
| `diagnose:read` | diagnose | read | 故障归属判定 | `GET /api/v1/diagnose/attribution` |
| `grants:read` | grants | read | 查看本人授权单与授权单详情 | `GET /api/v1/admin/grants/mine`、`GET /api/v1/admin/grants/{grant_id}` |
| `grants:apply` | grants | apply | 申请授权单 | `POST /api/v1/admin/grants` |
| `grants:approve` | grants | approve | 审批（通过 / 驳回）与查看待审批列表 | `GET /api/v1/admin/grants/pending`、`POST .../{grant_id}/approve`、`POST .../{grant_id}/reject` |
| `grants:extend` | grants | extend | 授权单延期 | `POST /api/v1/admin/grants/{grant_id}/extend` |
| `grants:revoke` | grants | revoke | 撤销他人授权单（本人撤销只校验归属） | `POST /api/v1/admin/grants/{grant_id}/revoke` |
| `ops:read` | ops | read | 查看接入批次与队列 | `GET /api/v1/ops/ingest/batches`、`GET .../batches/{batch_id}` |
| `ops:retry` | ops | retry | 重试失败批次 | `POST /api/v1/ops/ingest/batches/{batch_id}/retry` |
| `audit:read` | audit | read | 查询审计日志（独立审计库） | `GET /api/v1/audit/logs` |
| `policy:read` | policy | read | 查看策略表 | `GET /api/v1/auth/policies` |
| `policy:manage` | policy | manage | 增删策略 | `POST /api/v1/auth/policies`、`POST /api/v1/auth/policies/remove` |

## 3. 角色授权矩阵

`✓` 表示策略表中存在该角色 → 能力行；空白表示无。

| 能力码 | sys_admin | security_admin | audit_admin | dept_admin | building_admin | viewer |
| --- | --- | --- | --- | --- | --- | --- |
| `person:read` | ✓ | ✓ | ✓ | ✓ | | ✓ |
| `person:consent` | ✓ | ✓ | ✓ | ✓ | | |
| `person:export` | ✓ | ✓ | ✓ | ✓ | | |
| `person:import` | ✓ | ✓ | | | | |
| `access:read` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `diagnose:read` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `grants:read` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `grants:apply` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `grants:approve` | ✓ | ✓ | | | | |
| `grants:extend` | ✓ | ✓ | | | | |
| `grants:revoke` | ✓ | ✓ | | | | |
| `ops:read` | ✓ | ✓ | ✓ | | | |
| `ops:retry` | ✓ | ✓ | | | | |
| `audit:read` | ✓ | | ✓ | | | |
| `policy:read` | ✓ | ✓ | ✓ | | | |
| `policy:manage` | ✓ | | | | | |

说明：

- `sys_admin` 除策略表种子外还有硬编码直通，因此上表 16 项全部可用；种子本身也写了全部 16 项（`person:consent` 由 0007 补齐）。
- `audit_admin` 额外持有 `person:export`（0007 补齐），与切换到 Casbin 前的硬编码集合保持一致。
- `building_admin` 只做通行流水与门点侧判定，无人员主数据与合规数据能力。
- `viewer` 是最小只读角色：能查人员基本字段与流水，看不到同意凭证，也不能导出 / 导入。

## 4. 新增或调整能力码的流程

1. 在 `app/auth/policy.py::CAPABILITIES` 登记 `(资源, 动作)`；
2. 新增 Alembic 迁移（只追加 / 删除策略行，不改表结构），写入或回滚对应角色行，并保证 `downgrade()` 精确删除；
3. 在 service 层用 `require_capability(...)` 落判定，禁止把判定放到路由层；
4. 前端在需要显隐的入口用 `auth.can('资源:动作')`，并在本文件第 2、3 节同步登记；
5. 跑 `uv run alembic heads`（单头）、`uv run pytest`（策略相关用例）与 `npm run build` 验证。
