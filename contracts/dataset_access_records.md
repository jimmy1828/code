# 数据集契约：access_records（通行流水，核心大表）

- 版本：v0.1（待确认）｜编制：2026-11-16｜目标表：`access_records`（按月 RANGE 分区）
- 提供方：门禁厂商 / 数据中心
- 消费方：门禁综合管理系统（按人/门点/时段查询、故障归属判定）

## 1. 业务用途

本系统唯一的大表，三年约三亿条。所有按人、按门点、按时段的查询都落在本表，
因此**字段含义、时间口径、幂等键必须在接入前一次性对齐**，事后改义代价极高。

## 2. 文件与批次

| 项 | 约定 |
| --- | --- |
| 文件名 | `access_records_{source_system}_{batch_id}.csv` |
| 表头 | 与第 3 节字段顺序一致，12 列 |
| 推送方式 | 增量，每 15 分钟一批（待确认 TBD-02） |
| 补录窗口 | 22:00–06:00，仅历史补录与大批量重放 |
| 单批上限 | 20 万行 / 200 MB（待确认 TBD-01） |
| 落库方式 | 校验通过后参数化 `executemany` 批量写入，绕过 ORM |
| 样例 | `samples/access_records_valid.csv`、`samples/access_records_invalid.csv` |

## 3. 字段定义

| 字段名 | 中文含义 | 类型(长度) | 必填 | 枚举/格式 | 空值规则 | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
| person_id | 人员标识 | VARCHAR(32) | 是 | persons.person_id | 不允许空 | 引用完整性失败即整批拒收 |
| gate_id | 门点标识 | VARCHAR(32) | 是 | access_points.gate_id | **不允许空** | 无门点信息的记录由提供方拦截，不得进入本系统 |
| access_time | 通行时间 | DATETIME(3) | 是 | `yyyy-MM-dd HH:mm:ss.SSS` | 不允许空 | **刷卡/识别发生时间，不是入库时间** |
| direction | 通行方向 | TINYINT | 是 | 1 进 / 2 出 | 不允许空 | 不提供「未知方向」 |
| auth_type | 认证方式 | TINYINT | 是 | 1 人脸 / 2 刷卡 / 3 二维码 | 不允许空 | 多因素时按主认证方式 |
| result | 通行结果 | TINYINT | 是 | 0 成功 / 1 拒绝 | 不允许空 | 是否扩展超时/故障待确认 TBD-AR-01 |
| device_id | 设备编号 | VARCHAR(32) | 否 | — | **允许空** | 空表示「数据缺失」，不等于「无设备」，展示为「—」 |
| batch_id | 接入批次号 | VARCHAR(64) | 是 | `{source_system}-{yyyyMMddHHmmss}-{4位序号}` | 不允许空 | 血缘；与本系统 ingest_batch 对应 |
| source_system | 来源系统 | VARCHAR(32) | 是 | TBD-00 编码表 | 不允许空 | 幂等键组成部分 |
| ingest_at | 入库时间 | DATETIME(3) | 否 | 由本系统写入 | 列必须保留但值为空 | **接入方不得填写**，由本系统统一写入 |
| raw_row_id | 源记录标识 | VARCHAR(64) | 是 | 源系统事件 ID；无事件 ID 时用文件行号 | 不允许空 | 幂等键组成部分；同一 `source_system` 内不得重复 |

## 4. 枚举全表

| 枚举 | 取值 | 含义 | 备注 |
| --- | --- | --- | --- |
| direction | 1 | 进 | 进入楼栋/区域 |
| direction | 2 | 出 | 离开楼栋/区域 |
| auth_type | 1 | 人脸 | 不含特征本体 |
| auth_type | 2 | 刷卡 | 卡号不落本系统 |
| auth_type | 3 | 二维码 | — |
| result | 0 | 成功 | 闸机放行 |
| result | 1 | 拒绝 | 无权限、卡失效、人脸不匹配等 |
| result | 2 | （待确认） | 设备超时/故障，TBD-AR-01 未闭环前禁止出现 |

## 5. 主键、唯一键与幂等

- 主键：`(id, access_time)`。分区表要求主键包含分区键，`id` 只保证表内自增唯一。
- 唯一键：逻辑幂等键为 `(source_system, raw_row_id)`；因 MySQL 要求分区表的唯一键必须包含分区列，物理唯一键为 `uk_src (source_system, raw_row_id, access_time)`（2026-11-19 调整，模型/迁移同步）。
- 查询索引：`idx_person_time (person_id, access_time)`、`idx_gate_time (gate_id, access_time)`。
- 重放同一批次：按 `batch_id` 判定，已完成批次直接拒收，不逐行去重。
- 同一 `raw_row_id` 重复出现（不同批次）：视为幂等冲突，该行丢弃并计入 `rejected_count`，不影响同批其他行？——**否**：本系统按整批校验，若出现冲突行则整批拒收，由提供方修正后重发。

## 6. 时区与时间口径

- `access_time` 为 `Asia/Shanghai` 本地时间，精度毫秒。
- 合理区间：不早于补录窗口允许的最早时间（一期 90 天，TBD-AR-02），不晚于当前时间 + 5 分钟（时钟偏差容忍）。
- `ingest_at` 由本系统在写入时生成，用于计算接入水位（`lag_minutes = now - max(access_time)` 按数据集统计）。
- 跨月批次无需拆分文件：行级按 `access_time` 路由到对应月份分区。

## 7. 更新语义

- 流水**只追加，不修改**：本系统不提供 UPDATE 接口，也不接受覆盖写。
- 上游更正（补录/纠错）以**新批次 + 新 `raw_row_id`** 追加，原记录保留；重复计数由对账规则解释（TBD-AR-04）。
- 删除不通过报文表达；如遇合规要求删除，走数据安全事件流程并写入审计。

## 8. 四类校验规则

| 类别 | 规则 | 失败后果 |
| --- | --- | --- |
| 结构 | 12 列齐全；长度符合上表；时间可解析；空值仅允许 `device_id`/`ingest_at` | 整批拒收 |
| 业务 | `direction`/`auth_type`/`result` 在枚举内；`access_time` 在合理区间；`person_id` 非空 | 整批拒收 |
| 一致性 | 批内 `raw_row_id` 不重复；`batch_id` 与 manifest 一致；条数与 `declared_count` 一致 | 整批拒收 |
| 引用完整性 | `person_id` 在 persons 存在；`gate_id` 在 access_points 存在 | 整批拒收 |

异常样例（`samples/access_records_invalid.csv`）：

| 行号 | 违规字段 | 取值 | 期望处置 |
| --- | --- | --- | --- |
| 1 | direction | 3 | 业务校验失败：枚举外 |
| 2 | auth_type | 9 | 业务校验失败：枚举外 |
| 3 | access_time | `2026/11/16 08:00` | 结构校验失败：格式不符合 `yyyy-MM-dd HH:mm:ss.SSS` |
| 4 | person_id | 空 | 结构校验失败：必填为空 |
| 5 | gate_id | `GATE-NOT-EXIST` | 引用完整性失败：台账中不存在 |
| 6 | result | 2 | 业务校验失败：待确认枚举，未确认前禁止出现 |

## 9. SLA 与异常处置

| 项 | 约定 |
| --- | --- |
| 推送时效 | 每 15 分钟一批；`lag_minutes > 45` 告警（间隔 3 倍） |
| 批次成功判定 | 校验通过 + 入库条数 = 声明条数 |
| 失败重试 | 提供方修正后重发新 `batch_id`，最多 3 次 |
| 三方对账 | 声明条数 ↔ 入库条数 ↔ 业务预期条数，差异 > 0.5% 告警 |
| 落盘保留 | staging 原始文件 7 天 |
| 规则变更 | 提前 15 个工作日书面通知，灰度 1 个批次后全量 |

## 10. 待确认

> **冻结状态（v0.1 试行，2026-11-17）**：本表条目已全部按推荐值冻结，接入开发按此执行；外部签认结果以 [TBD 确认单](tbd_confirmation_v0.1.xlsx) 为准，如与本表不一致则升 v0.2。

| 编号 | 问题 | 冻结值（v0.1） |
| --- | --- | --- |
| TBD-AR-01 | `result` 是否扩展 2 超时 / 3 设备故障 | 一期仅 0/1，扩展需同步故障归属判定规则 |
| TBD-AR-02 | 补录可追溯的最早时间 | 一期允许最近 90 天 |
| TBD-AR-03 | 跨天批次的 `access_time` 与 `batch_id` 关系 | 按行时间路由分区，批次可跨天 |
| TBD-AR-04 | 上游更正记录的处理与去重口径 | 只追加，新批次新行号，原记录保留 |
| TBD-AR-05 | `device_id` 缺失是否记为故障依据 | 一期仅在展示层标注「数据缺失」 |
| TBD-AR-06 | 单批最大行数/文件大小最终值 | 20 万行 / 200 MB |

另有 8 项随源映射产生、已随 v0.1.1 冻结（2026-11-21）的相关项：TBD-S-01（`raw_row_id` 为 VARCHAR(64)）、TBD-S-03（图书馆单一模板重导，缺 direction 整批拒收）、TBD-S-04（空缺期门点固定 `LIB-MAIN`）、TBD-S-05（图书馆按 `RZLX` 映射 `auth_type`：`人脸识别`→1、`校园卡`→2、`二维码`→3，`未知` 整批拒收；2026-11-30 解冻）、TBD-S-06（公寓码表与空 STATUS 按成功）、TBD-S-07（公寓空 `gate_id` 整批拒收）、TBD-S-08（保卫处 `TSTAMP` 为入库时间）、TBD-S-09（一期可能不提供拒绝流水），详见 [mapping_source_systems.md](mapping_source_systems.md) §7。