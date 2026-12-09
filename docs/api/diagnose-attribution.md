# 故障归属判定接口文档

> 模块：`app/modules/diagnose`　　版本：v1　　更新日期：2026-12-09
>
> 本接口只读，不写任何业务数据；判定证据来自门点台账、通行流水与接入批次对账计数。

## 1. 接口概览

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `GET` |
| 路径 | `/api/v1/diagnose/attribution` |
| 鉴权 | 需已登录会话（会话 Cookie 由统一认证建立） |
| 数据范围 | 全局角色直通；楼栋管理员限本楼栋；其余角色需授权单 |
| 审计 | `QUERY` / `TRACE`，fail-closed（审计写失败即拒绝返回） |

## 2. 请求参数

| 参数 | 位置 | 类型 | 必填 | 约束 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `gate_id` | query | string | 是 | 1–32 字符 | 门点标识，对应 `access_points.gate_id` |
| `start` | query | datetime | 是 | ISO 8601 | 窗口开始时间 |
| `end` | query | datetime | 是 | ISO 8601，且晚于 `start` | 窗口结束时间（左闭右开） |

时间处理规则：

- 不带时区的时间按 `Asia/Shanghai` 本地时间直接使用；
- 带时区的时间统一换算为 `Asia/Shanghai` 后再查询；
- 查询跨度上限 **90 天**，超出返回 `422 RANGE_TOO_WIDE`。

请求示例：

```bash
curl -G 'http://127.0.0.1:8000/api/v1/diagnose/attribution' \
  --data-urlencode 'gate_id=LIB-MAIN' \
  --data-urlencode 'start=2026-12-01T00:00:00' \
  --data-urlencode 'end=2026-12-02T00:00:00' \
  -H 'Cookie: gams_session=<session-id>'
```

## 3. 成功响应

HTTP 200，统一响应包裹：

```json
{
  "code": 0,
  "message": "成功",
  "data": {
    "gate": {
      "gate_id": "LIB-MAIN",
      "gate_name": "图书馆正门",
      "building_id": "B01",
      "status": 1,
      "status_text": "启用",
      "direction_mode": 3,
      "direction_mode_text": "双向",
      "device_id": "DEV-01"
    },
    "window": {
      "record_count": 100,
      "direction_conflict_count": 0,
      "max_ingest_lag_seconds": 60,
      "avg_ingest_lag_seconds": 30.0
    },
    "reconcile": {
      "batch_count": 1,
      "declared_total": 1000,
      "accepted_total": 1000,
      "diff": 0,
      "diff_ratio": 0.0,
      "alert": false
    },
    "verdict": {
      "code": "none",
      "text": "未发现异常证据",
      "confidence": "low",
      "evidence": [
        "门点状态：启用",
        "窗口内通行流水：100 条，方向冲突 0 条",
        "最大入库时延：1 分钟（阈值 45 分钟）",
        "接入对账差异：0.0000%（阈值 0.50%，声明 1000 / 入库 1000）"
      ]
    },
    "grant_id": 12
  },
  "trace_id": "a1b2c3d4e5f60708"
}
```

### 3.1 `gate` 门点快照

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `gate_id` | string | 门点标识 |
| `gate_name` | string | 门点名称 |
| `building_id` | string | 所属楼栋，数据范围判定依据 |
| `status` | int | `1` 启用 / `2` 停用 / `3` 维修中 |
| `status_text` | string | 状态中文描述 |
| `direction_mode` | int | `1` 单向进 / `2` 单向出 / `3` 双向 |
| `direction_mode_text` | string | 方向模式中文描述 |
| `device_id` | string \| null | 主设备标识，`null` 表示台账未登记 |

### 3.2 `window` 窗口聚合

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `record_count` | int | 窗口内该门点通行流水条数 |
| `direction_conflict_count` | int | 流水方向与门点 `direction_mode` 冲突的条数（双向门点不冲突） |
| `max_ingest_lag_seconds` | int \| null | 最大入库时延 = `max(ingest_at - access_time)`；无样本为 `null` |
| `avg_ingest_lag_seconds` | number \| null | 平均入库时延，保留 1 位小数；无样本为 `null` |

### 3.3 `reconcile` 接入对账

统计窗口内 `dataset=access_records` 且批次开始时间落在窗口内的全部接入批次。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `batch_count` | int | 参与对账的批次数，`0` 表示窗口内无批次 |
| `declared_total` | int | 声明条数合计 |
| `accepted_total` | int | 校验通过（入库）条数合计 |
| `diff` | int | `abs(declared_total - accepted_total)` |
| `diff_ratio` | number | `diff / declared_total`，保留 6 位小数；声明为 0 时为 0 |
| `alert` | bool | `diff_ratio > 0.005`（0.5%） |

### 3.4 `verdict` 判定结果

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `code` | string | 归属结论，见下表 |
| `text` | string | 结论说明 |
| `confidence` | string | `high` / `medium` / `low` |
| `evidence` | string[] | 判定所依据的证据描述（不含证件号、人脸特征等敏感信息） |

`code` 取值：

| code | 含义 | 置信度 | 触发条件 |
| --- | --- | --- | --- |
| `device` | 设备/门点故障 | high | 门点 `status=3` 维修中 |
| `ingestion` | 接入链路故障 | high | 最大入库时延 > 45 分钟，或对账差 > 0.5% |
| `data_quality` | 数据质量问题 | medium | 窗口内存在方向冲突流水 |
| `none` | 未发现异常 | medium / low | 门点停用（medium），或证据均未触发（low） |
| `unknown` | 证据不足 | low | 门点启用但窗口内无流水，无法区分无人通行/设备离线/上游漏传 |

判定优先级（自上而下，命中即返回）：

1. 门点维修中 → `device`
2. 门点已停用 → `none`
3. 入库时延超阈 → `ingestion`
4. 对账差异超阈 → `ingestion`
5. 窗口内无流水 → `unknown`
6. 存在方向冲突 → `data_quality`
7. 其余 → `none`

### 3.5 `grant_id`（可选）

跨楼栋查询使用授权单时返回；未使用授权单时不出现该字段。

## 4. 错误响应

| HTTP | code | 场景 | message 示例 |
| --- | --- | --- | --- |
| 400 | `40001` | `end` 不晚于 `start` | 结束时间必须晚于开始时间 |
| 401 | `40101` | 未登录或会话失效 | 未登录或登录已失效 |
| 403 | `40301` | 角色无诊断权限 | 无权执行故障归属判定 |
| 403 | `40302` | 门点不在本楼栋范围且无授权单 | 超出本部门/本楼栋的数据范围 |
| 404 | `40401` | 门点不存在 | 门点不存在 |
| 422 | `42201` | 查询跨度超过 90 天 | 查询跨度不得超过 90 天 |
| 422 | — | 缺少必填参数或格式不合法（框架校验） | — |
| 503 | `50301` | 审计服务不可用，拒绝返回数据 | 审计服务不可用，本次请求已拒绝 |

错误响应同样使用统一包裹，`data` 通常为 `null`：

```json
{
  "code": 40302,
  "message": "超出本部门/本楼栋的数据范围",
  "data": null,
  "trace_id": "a1b2c3d4e5f60708"
}
```

## 5. 审计行为

| 项目 | 规则 |
| --- | --- |
| `action` | `QUERY` |
| `purpose` | `TRACE` |
| `target_id` | 请求的 `gate_id` |
| `query_cond` | `gate_id`、`start`、`end`（ISO 8601，本地时间） |
| `result_cnt` | 成功时为 `window.record_count`；任何异常路径为 `0` |
| `grant_id` | 使用授权单时记录授权单 ID |
| fail-closed | 审计写入失败直接返回 `503`，不返回判定数据 |

审计仅记录查询条件与计数，不记录返回内容。

## 6. 权限与数据范围

| 角色 | 权限 |
| --- | --- |
| `sys_admin` / `security_admin` / `audit_admin` | 全局可用 |
| `dept_admin` / `building_admin` / `viewer` | 按 `principal.building_ids` 判定；未覆盖目标楼栋时需授权单 |
| 其他角色 | 403 `PERMISSION_DENIED` |

不在本楼栋范围时，需存在覆盖该 `building_id` 的有效跨部门授权单，否则返回 403 `SCOPE_NOT_ALLOWED`。

## 7. 备注

- 本接口为只读，不产生业务数据变更。
- 阈值直接采用契约冻结值：入库时延 45 分钟、对账差异 0.5%，服务端不可通过参数覆盖。
- 通行流水中 `result` 仅区分成功/拒绝，拒签记录不作为归属证据。
- 判定结论为证据推断，`unknown` 表示现有数据不足以定位，需结合现场核验。
