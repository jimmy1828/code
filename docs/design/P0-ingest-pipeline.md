# P0 详细设计：闭合接入链路（staging → ingest_queue → access_records）

| 项 | 内容 |
| --- | --- |
| 文档版本 | v1.2（已按实现校准） |
| 编制日期 | 2026-12-03 |
| 适用范围 | 生产接入链路补齐，不改变既有契约字段与前端 |
| 关联约束 | `AGENTS.md` 十条安全红线、§3 模块边界、§5 数据与审计约定 |

---

## 1. 背景与问题

当前接入链路的前半段（文件 → 校验 → staging 落盘）和后半段（队列 → 写库）都已实现，但**两段之间没有生产触发方**：

1. `python -m ingest` 处理完 CSV 后，仅在 staging 下写 `clean.csv` 与 `report.json`，不触碰数据库（`ingest/pipeline.py` 注释明确“不写任何数据库表”）。
2. `app/modules/ops/queue.py` 的 `enqueue()` 只被单元测试调用，生产代码中无任何调用点；`process_pending()` 虽由 APScheduler 每 60 秒轮询（`app/modules/ops/scheduler.py`），但队列永远为空。
3. 结果是：数据中心的文件校验通过、干净文件已生成，但 `access_records` 永远没有新数据，系统“接得进来、落不了库”。

P0 的唯一目标就是**补上这一段**：让通过校验的批次自动进入队列并完成写库，让未通过的批次在运维侧可见，且不引入消息队列、不跨模块 import。

---

## 2. 目标与非目标

### 2.1 目标

| 编号 | 目标 | 可验证结果 |
| --- | --- | --- |
| G1 | 新批次自动入队 | staging 出现合法 `report.json` 后，无需人工操作，≤2 个轮询周期内 `ingest_queue` 出现待处理行 |
| G2 | 合法批次自动入库 | 队列处理后 `ingest_batch.status=5`，`access_records` 行数 = `accepted_count` |
| G3 | 无效批次可追溯 | 校验不通过的批次在 `ingest_batch` 留下 `status=6` 与 `reject_reason`，不再“凭空消失” |
| G4 | 重复投递不重复入库 | 同一 `batch_id` 重复扫描/重复投递，不新增队列行，不重复写流水 |
| G5 | 运维可查询、可重试 | 提供只读查询与失败重试接口，走审计 fail-closed |
| G6 | 崩溃可自愈 | 进程在处理中被杀掉后，重启能回收“处理中”队列行 |
| G7 | 生产可部署 | app 与 ingest 共用同一 staging 路径，容器内路径与报告内绝对路径一致 |

### 2.2 非目标（明确不做）

- 不引入消息队列、Celery、Kafka 等（`AGENTS.md` §1）。
- 不实现 xlsx 解析、不做多数据集（一期仅 `access_records`）。
- 不自动重跑“整批拒收”的批次；拒收批次由上游修数据后以新批次号重投。
- 不做前端页面；P0 只交付 HTTP 接口与后台任务。
- 不修改 `contracts/` 中任何字段口径；本设计不新增业务字段。
- 不把扫描器放进 `ingest/`：`ingest/` 禁止 import `app.modules`，扫描与入队属于 `app/modules/ops` 职责。

---

## 3. 现状核对（代码事实）

| 位置 | 事实 | 对 P0 的影响 |
| --- | --- | --- |
| `app/modules/ops/queue.py:64` | `enqueue()` 生产无调用方 | 需新增扫描器调用 |
| `app/modules/ops/queue.py:39` | 按 `batch_id` 查最新行，非 FAILED 直接返回 | 天然幂等，可直接被周期扫描重复调用 |
| `app/modules/ops/models.py:37` | `IngestQueue` 仅普通索引 `idx_queue_batch`，无唯一约束 | 两个扫描实例并发时可能插入重复行，需唯一约束 |
| `ingest/staging/store.py:write_report` | `path.write_text()` 直接覆盖 | 扫描器可能读到半截 JSON，需原子替换 |
| `app/modules/ops/service.py:load_report` | 无效报告抛 `IngestRejectedError`，且此前不写 `ingest_batch` | 拒收批次无 DB 痕迹，需单独登记 |
| `app/modules/ops/queue.py:127` | `process_next` 领取后置 `PROCESSING`，进程中断则永久停留 | 需启动时回收陈旧“处理中”行 |
| `app/modules/ops/scheduler.py:64` | 已有队列轮询（60s）与分区预建（01:00） | 新增扫描任务复用同一 APScheduler |
| `deploy/docker-compose.prod.yml:26` | app 未挂载 staging 卷；镜像以只读根文件系统运行 | 需挂载共享 staging（只读） |
| `app/core/config.py:41` | 已有 `ingest_staging_dir="/data/gams/staging"` | 扫描根目录直接复用，不新增同义配置 |
| `app/auth/cas.py:9` | 角色：`sys_admin / security_admin / audit_admin / dept_admin / viewer` | ops 接口按角色白名单限权 |

---

## 4. 总体方案

### 4.1 数据流

```
数据中心投递 CSV
        │
        ▼
 ingest 进程（现有）: 校验 → staging/<source>/<dataset>/<batch_id>/
        │                         ├── raw/<原文件>
        │                         ├── clean.csv
        │                         └── report.json   ← 原子写（新增）
        ▼
 ops.scanner（新增，APScheduler 每 60s）
        │  遍历 staging，按 mtime 过滤、按批次数限量
        ├── valid=true  → ops.queue.enqueue(report.json)   （已有）
        └── valid=false → ops.service.record_rejected_report()  （新增）
        ▼
 ingest_queue（新增唯一约束 batch_id）
        │
        ▼
 ops.queue.process_next → ops.service.apply_report（已有）
        │   建分区 → ingest_batch=4 → 参数化 executemany → status=5
        ▼
 access_records（按月分区）
```

### 4.2 关键决策

| 决策 | 选择 | 理由 |
| --- | --- | --- |
| 触发方式 | app 内 APScheduler 周期扫描 staging | 不引入 MQ；部署简单；与现有队列轮询同源 |
| 扫描位置 | `app/modules/ops/scanner.py` | 入队与批次登记属于 ops 职责；满足模块边界 |
| 幂等基准 | `batch_id`（DB 唯一约束 + `enqueue` 已有语义） | 重复扫描、多实例扫描都安全 |
| 原子性 | `os.replace` 临时文件 | 扫描器永远不会读到半截 JSON |
| 拒收可见性 | 写 `ingest_batch.status=6` | 复用既有状态语义，不新增表 |
| 绝对路径依赖 | 宿主机路径与容器内路径保持一致 | `report.json` 内 `clean_path` 为绝对路径，路径不一致即失败 |

---

## 5. 详细设计

### 5.1 `report.json` 原子写

**文件**：`ingest/staging/store.py`

将 `write_report` 改为“同目录临时文件 + `os.replace`”：

```python
import os
import tempfile

def write_report(report: Mapping[str, Any], path: Path) -> Path:
    """写 JSON 报告（UTF-8，中文不转义）；原子替换，读取方不会见到半截文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(dict(report), ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return path
```

约束与说明：

- 临时文件必须与目标同目录，保证 `os.replace` 是同文件系统原子操作。
- `clean.csv` 在 `report.json` 之前写出（现有顺序），因此“report 存在 ⇒ clean 存在”成立；`clean.csv` 无需原子写。
- 扫描器只认文件名恰为 `report.json` 的文件，`.tmp` 天然被忽略；异常残留的 `.tmp` 不影响业务。
- 不改 `stage_raw` / `write_clean_csv` 的行为，避免影响既有测试。

### 5.2 扫描器

**新增文件**：`app/modules/ops/scanner.py`

#### 5.2.1 接口

```python
@dataclass(slots=True)
class ScanSummary:
    scanned: int = 0     # 命中的 report.json 数
    enqueued: int = 0    # 新入队数
    rejected: int = 0    # 登记为整批拒收的批次数
    skipped: int = 0     # 已入队/已登记/静默期/回看窗口外等跳过数
    invalid: int = 0     # 结构损坏、字段非法等无法处理的报告数
    truncated: bool = False  # 是否触达单轮上限

async def scan_staging_once(
    *,
    full: bool = False,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> ScanSummary: ...
```

> 陈旧「处理中」回收位于 `app/modules/ops/queue.py:recover_stale_processing()`，由 lifespan 调用，
> 不属于扫描器职责（见 5.5）。

#### 5.2.2 遍历规则

- 根目录：`get_settings().ingest_staging_dir`。
- 只遍历深度固定为 `<root>/<source_system>/<dataset>/<batch_id>/report.json`（4 层），使用 `os.scandir` 逐层遍历，不递归全盘、不跟随符号链接；每层仅接受真实目录（`follow_symlinks=False`），`report.json` 必须是普通文件（`S_ISREG`）。
- 目录不存在或不可读时返回空迭代，不抛异常。
- 过滤条件（全部用 epoch 秒，避免容器 TZ=UTC 与业务 TZ 混用）：
  - `entry.name == "report.json"`；
  - 增量模式：`st_mtime >= time.time() - lookback_hours * 3600`；
  - 静默期：`st_mtime <= time.time() - settle_seconds`，避免与正在写入的批次抢跑（原子替换后其实已安全，静默期是双保险）。
- `full=True` 时忽略回看窗口（启动兜底），但仍受 `max_reports` 上限与静默期约束。
- 排序：按 `st_mtime` 升序处理，保证先到先入。
- 达到 `max_reports` 即停止本轮，返回 `truncated=True`，由下一轮继续；日志只记计数。

#### 5.2.3 单份报告的处理

1. 读取 JSON（`utf-8`）。解析失败、非 JSON 对象、缺 `batch_id`（长度须 1..64）、`source_system` 缺失或长度 >32、`dataset != "access_records"` → `invalid += 1`，记录 `logger.warning("接入报告不可用 name=%s", path.parent.name)`，**只输出批次目录名，不输出完整路径、不输出行内容**。
2. 路径校验：`Path(clean_path).resolve().is_relative_to(Path(root).resolve())` 且 `is_file()` 为真。越界或不存在 → 走“拒收登记”，原因固定为 `report:clean_path:out_of_staging_root`，不把绝对路径写入 `reject_reason`；登记成功计 `rejected`，登记被跳过（已完成/同原因已登记）计 `skipped`。
3. `valid is True` → 先查 `ingest_queue` 是否已有该批次（`latest_status`）。已有任意状态（含失败）→ `skipped += 1`，**不自动重跑失败批次**（重试走运维接口）；无队列行才 `await enqueue(report_path)`。异常按单项隔离（`invalid += 1`），不影响同轮其它批次。
4. `valid is not True` → `await record_rejected_report(report_path)`；已存在且 `status=5` 的批次不降级；同一原因已登记为 `status=6` 时不重复写库。

> 扫描器不 import `ingest`。来源系统取值不做本地白名单硬编码，只校验长度 ≤32、`dataset == "access_records"`；来源合法性由接入层负责。

#### 5.2.4 并发与重复

- 单实例：APScheduler 任务 `max_instances=1, coalesce=True`。
- 多实例/多 worker：数据库 `ingest_queue.batch_id` 唯一约束兜底；`enqueue` 捕获 `IntegrityError` 后回滚并重新查询既有行（见 5.4）。
- 扫描器本身无状态，可安全重复执行。

### 5.3 拒收批次登记

**文件**：`app/modules/ops/service.py`

新增：

```python
@dataclass(frozen=True, slots=True)
class RejectedReport:
    batch_id: str
    source_system: str
    dataset: str
    declared_count: int
    received_count: int
    accepted_count: int
    rejected_count: int
    first_reason: str | None

async def record_rejected_report(
    report_path: Path,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    reason: str | None = None,
) -> bool: ...
```

行为：

- 读取 `report.json`（只读 `batch_id/source_system/dataset/declared_count/received_count/accepted_count/rejected_count/first_reason`，忽略 `violations` 明细）；计数项非法（非数字）按 0 处理。
- `batch_id` 缺失、长度 >64、`dataset != "access_records"`、JSON 损坏 → 返回 `False`，不写库。
- 已存在同 `batch_id` 且 `status == STATUS_DONE(5)` → 返回 `False`，**禁止把已完成批次改写成拒收**。
- 已存在且 `status == STATUS_REJECTED(6)` 且 `reject_reason` 与本次相同 → 返回 `False`（扫描器每轮重复扫描不重复写库）。
- 已存在其它状态 → 更新为 `status=6`、`reject_reason = (reason or first_reason or "未通过校验")[:512]`、counts、`staging_path=str(report_path.parent)`、`finished_at=now_local()`。
- 不存在 → 新建 `IngestBatch(status=6, started_at=now_local(), finished_at=now_local(), ...)`。
- `reject_reason` 只允许接入层生成的 `分类:字段:原因` 短串（如 `structure:card_no:源文件缺少必需列`），**不得写入任何人员标识或行内容**；超长截断到 512。

`ingest_batch.status` 语义沿用模型注释：1 待校验 / 2 校验中 / 3 校验通过 / 4 入库中 / 5 完成 / 6 整批拒收。

### 5.4 队列唯一约束与并发幂等

#### 5.4.1 迁移

**新增文件**：`migrations/versions/0004_ingest_queue_unique_batch.py`

> 前置问题已修复：`0002_grant_decision_audit.py` 原与 `0002_person_alias.py` 同为
> `revision="0002"`，现已改为 `revision="0003"`、`down_revision="0002"` 并重命名为
> `0003_grant_decision_audit.py`。当前迁移链为 `0001 → 0002 → 0003 → 0004(head)`，
> 本迁移以 `0003` 为父节点。

```python
revision = "0004"
down_revision = "0003"

def upgrade() -> None:
    # 历史并发脏数据先收敛为“每个 batch_id 保留 queue_id 最大的一行”
    op.execute(
        "DELETE q1 FROM ingest_queue q1 "
        "JOIN ingest_queue q2 "
        "  ON q1.batch_id = q2.batch_id AND q1.queue_id < q2.queue_id"
    )
    op.drop_index("idx_queue_batch", table_name="ingest_queue")
    op.create_unique_constraint("uk_queue_batch", "ingest_queue", ["batch_id"])
```

说明：

- 删除重复行只影响运维队列（可重建、非审计数据），保留最新一行；升级前先执行
  `SELECT batch_id, COUNT(*) c FROM ingest_queue GROUP BY batch_id HAVING c > 1;`
  留档核对。
- MySQL 唯一约束自带索引，原普通索引 `idx_queue_batch` 冗余，一并删除。
- `downgrade()` 反向：删唯一约束、恢复普通索引（不回填被删除的重复行）。

#### 5.4.2 模型同步

**文件**：`app/modules/ops/models.py`

```python
__table_args__ = (
    Index("idx_queue_status_time", "status", "enqueued_at"),
    UniqueConstraint("batch_id", name="uk_queue_batch"),
)
```

需保证 `uv run alembic check` 通过（模型与迁移一致）。

#### 5.4.3 `enqueue` 竞态兜底

**文件**：`app/modules/ops/queue.py`

插入分支捕获唯一键冲突：

```python
try:
    session.add(row)
    await session.commit()
except IntegrityError:
    await session.rollback()
    latest = (await session.execute(_LATEST_SQL, {"batch_id": report.batch_id})).first()
    if latest is None:
        raise
    return int(latest[0])
```

不改变现有的“已存在且非 FAILED 直接返回 / FAILED 重置”语义。

### 5.5 队列处理语义补齐

**文件**：`app/modules/ops/queue.py`

1. **拒收也留痕**：`process_next` 捕获 `IngestRejectedError` 后，在标记队列 `FAILED` 之外，best-effort 调用
   `record_rejected_report(report_path)`；该调用失败只记 `logger.warning("拒收登记失败 type=%s", type(exc).__name__)`，不覆盖原始队列失败结果。
2. **陈旧处理中回收**：新增 `recover_stale_processing()`：
   ```sql
   UPDATE ingest_queue
      SET status = 1, updated_at = :now
    WHERE status = 2 AND updated_at < :cutoff
   ```
   由 lifespan 启动时调用一次（`cutoff = now - stale_minutes`，默认取 `ingest_stale_processing_minutes=30`），返回回收行数（`rowcount`）。不自动抢占正在运行的任务，仅处理明显超时的行；`apply_report` 本身幂等（status=5 直接 skip），重复执行安全。
3. **已入队判定**：新增 `latest_status(batch_id) -> int | None`，只查 `_LATEST_SQL` 的状态列，供扫描器判断“是否已有队列行”，避免为判定而加载整行。

### 5.6 运维接口

**新增文件**：`app/modules/ops/router.py`；**修改**：`app/main.py` 装配路由。

#### 5.6.1 鉴权

```python
OPS_READ_ROLES = frozenset({"sys_admin", "security_admin", "audit_admin"})
OPS_RETRY_ROLES = frozenset({"sys_admin", "security_admin"})
```

- 角色判定放在 service 层（红线 §2-10），路由层只注入 `Principal`。
- 查询类接口使用 `Depends(require_audit("QUERY"))`，先成功写审计再返回数据（fail-closed）。
- 重试接口使用 `require_audit("INGEST_RETRY")`：提交前记 `ATTEMPT`，提交后补记 `SUCCESS`（与 `admin` 模块变更类接口一致）。

#### 5.6.2 接口清单

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/ops/ingest/batches` | 批次列表，支持 `source_system` / `status` / `dataset` / `page` / `size` |
| GET | `/api/v1/ops/ingest/batches/{batch_id}` | 批次详情（含队列最新状态） |
| POST | `/api/v1/ops/ingest/batches/{batch_id}/retry` | 仅对队列 `FAILED` 行重置为待处理 |

#### 5.6.3 响应字段（不暴露绝对路径）

`BatchView.to_dict()` 实际结构：

```text
batch_id, source_system, dataset,
declared_count, received_count, accepted_count, rejected_count,
status, status_text, reject_reason,
started_at, finished_at,
queue: { status, retry_count, last_error_type }
```

- 不返回 `staging_path`、`clean_path`、`raw` 文件名，避免暴露宿主目录结构。
- `queue.last_error_type` **只返回异常类型**：取库内 `last_error`（形如 `TypeError: ...`）的 `:` 前部分，去空白并截断到 64 字符。完整消息仅保留在库内供管理员排查。
- 队列不存在时 `queue.status/retry_count/last_error_type` 均为 `null`（批次可能校验未通过或尚未入队）。
- `status_text` 由常量映射：`1 待校验 / 2 校验中 / 3 校验通过 / 4 入库中 / 5 完成 / 6 整批拒收`；未知状态返回 `未知`。

#### 5.6.4 重试规则

- 角色不在 `OPS_RETRY_ROLES` → `PermissionDeniedError`。角色判定在 service 层，路由层只注入 `Principal`。
- 无队列行：`ingest_batch` 也不存在 → `NotFoundError`；仅批次存在但未入队 → `InvalidParamError("批次尚未入队，无需重试")`。
- 队列状态不是 `FAILED(4)` → `InvalidParamError("仅失败的批次可重试")`。
- 重置：`status=1`、`retry_count=retry_count+1`、`last_error=NULL`、`updated_at=now_local()`；`WHERE` 条件同时带 `queue_id` 与 `status=FAILED`，`rowcount != 1` 说明已被并发处理 → `InvalidParamError("批次已被处理，请刷新后重试")`。
- 审计：`ATTEMPT` 在 `commit` 前写入，`SUCCESS` 在 `commit` 后补写；上述所有拒绝分支也先写一条 `result_cnt=0` 审计再抛错（fail-closed）。
- 重试不重置 `ingest_batch` 状态；若其 `status=4 入库中`，写库时会被 `apply_report` 重算。

#### 5.6.5 查询实现

同模块内 `IngestBatch` 与 `IngestQueue` 可直接关联（不跨模块）：

```python
_BATCH_COLUMNS = (
    IngestBatch.batch_id, IngestBatch.source_system, IngestBatch.dataset,
    IngestBatch.declared_count, IngestBatch.received_count,
    IngestBatch.accepted_count, IngestBatch.rejected_count,
    IngestBatch.status, IngestBatch.reject_reason,
    IngestBatch.started_at, IngestBatch.finished_at,
    IngestQueue.status, IngestQueue.retry_count, IngestQueue.last_error,
)

stmt = (
    select(*_BATCH_COLUMNS)
    .select_from(IngestBatch)
    .outerjoin(IngestQueue, IngestQueue.batch_id == IngestBatch.batch_id)
    .order_by(IngestBatch.started_at.desc(), IngestBatch.batch_id.desc())
    .limit(size)
    .offset((page - 1) * size)
)
```

按列读取而非 `select(IngestBatch, IngestQueue)`，避免 ORM 实体加载与字段膨胀；队列列通过 `outerjoin` 关联（`uk_queue_batch` 保证每个 `batch_id` 至多一行，不会产生笛卡尔放大）。

分页上限 `size <= 100`，默认 20；总数另用 `COUNT(*)`。审计写入 `query_cond`：只包含过滤器（如 `source=dc_dorm;status=6;dataset=access_records;page=1;size=20`），不含人员信息；`result_cnt` 为当前页条数。详情查询不存在时同样先写 `result_cnt=0` 审计再抛 404。

### 5.7 配置项

**文件**：`app/core/config.py`（新增字段 + 正数/非负校验）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `GAMS_INGEST_SCAN_ENABLED` | `true` | 总开关；关闭时调度器只注册队列轮询与分区任务。测试环境由 `env=test` 整体不启调度 |
| `GAMS_INGEST_SCAN_INTERVAL_SECONDS` | `60` | 扫描任务周期 |
| `GAMS_INGEST_SCAN_LOOKBACK_HOURS` | `72` | 增量回看窗口；`0` 表示不按时间过滤（非负校验） |
| `GAMS_INGEST_SCAN_SETTLE_SECONDS` | `30` | 静默期，避免抢跑 |
| `GAMS_INGEST_SCAN_MAX_REPORTS` | `200` | 单轮最多处理报告数 |
| `GAMS_INGEST_STALE_PROCESSING_MINUTES` | `30` | 处理中行回收阈值 |

同步更新 `.env.example` 与 `deploy/.env.example`（只写默认值，不含任何密钥）。

校验：`interval/settle/max_reports/stale_minutes` 为正整数；`lookback_hours` 为非负整数。

### 5.8 调度装配

**文件**：`app/modules/ops/scheduler.py`

- 新增任务 `ops:ingest_scan`，`IntervalTrigger(seconds=settings.ingest_scan_interval_seconds)`，`max_instances=1`、`coalesce=True`。
- 任务体 `scan_staging_job()`：仅调用 `scan_staging_once()`，异常只记类型与计数，不打印堆栈内容。
- **启动兜底顺序**（`app/main.py` 的 lifespan，`env != "test"` 时）：
  1. `recover_stale_processing()`（回收上次进程残留的“处理中”）；
  2. `scan_staging_once(full=True)`（把停机期间落盘的批次补入队）；
  3. `scheduler.start()`。
- 启动扫描失败不得阻止应用启动（只记 `logger.error`），避免因 staging 权限问题导致 API 整体不可用。

### 5.9 部署与卷

**文件**：`deploy/docker-compose.prod.yml`

核心约束：`report.json` 内的 `clean_path` 是**绝对路径**，因此 ingest 进程与 app 容器必须看到**完全相同的路径**。

方案 A（推荐，宿主机投递 + 容器只读）：

- 数据中心/接入作业把文件写到宿主机 `/data/gams/staging`，ingest 也在宿主机以同一路径运行。
- app 挂载：`- /data/gams/staging:/data/gams/staging:ro`。
- 目录属主设为 `10001:10001`（镜像固定 uid/gid），权限 `0750`；app 只需读。
- app 仍保持 `read_only: true`，不因挂载改变根文件系统策略。

方案 B（接入也容器化）：

- 新增命名卷 `gams-staging`，app 与 ingest 一次性服务用**相同挂载点** `/data/gams/staging`；
- ingest 服务以 `profiles: ["ingest"]` 隔离，`volumes: [gams-staging:/data/gams/staging]`（可写），执行
  `docker compose -f deploy/docker-compose.prod.yml run --rm ingest python -m ingest --source <src> --dataset access_records --input <path>`。

无论哪种方案：

- app 侧挂载一律 `:ro`；P0 不需要 app 写 staging。
- **P0 实际实现采用方案 A**：`deploy/docker-compose.prod.yml` 的 `app` 服务仅增加
  `- /data/gams/staging:/data/gams/staging:ro`；方案 B 的 `ingest` 一次性服务不在本期范围。
- 若路径无法保持一致，扫描器会把批次登记为拒收（`clean_path_out_of_staging_root`），**不会**去猜测或改写路径。
- 文档同步更新 `deploy/README`（若存在）与 `deploy/.env.example` 注释。

### 5.10 时间与路径一致性

- 扫描过滤全部使用 `time.time()` / `st_mtime`（epoch 秒），不依赖进程本地时区；容器即使 `TZ=UTC` 也不影响。
- 业务时间仍由 `now_local()` 写库（`Asia/Shanghai`），二者不混用。
- 路径校验统一 `Path(...).resolve()` 后做父子判断，防止 `..` 穿越与符号链接逃逸。

---

## 6. 异常与边界

| 场景 | 处理 | 结果 |
| --- | --- | --- |
| report 写入中途崩溃 | 只留 `.tmp`，扫描器忽略 | 该批未入队，重投时 `stage_raw` 会因同名文件已存在而报错，由接入侧处理 |
| `report.json` 结构损坏 | 计入 `invalid`，日志只记目录名与异常类型 | 不入队、不写库，等待上游重投 |
| `valid=false` | `record_rejected_report` 写 `status=6` | 运维接口可见；不自动重试 |
| `clean.csv` 被误删 | 队列 apply 抛 `IngestRejectedError` → 队列 FAILED，同时登记 `status=6` | 需人工修复后重投 |
| 同一批次被扫描两次 | `enqueue` 查最新行直接返回 | 不新增行 |
| 两个 app 实例同时扫描 | 唯一约束 + `IntegrityError` 兜底 | 只保留一行 |
| 单轮报告过多 | `max_reports` 截断，下一轮继续 | 不阻塞调度 |
| 进程在处理中崩溃 | 启动时 `recover_stale_processing` 回收 | 重新入队，幂等重放 |
| 批次已 `status=5` 被重投 | `apply_report` 直接 skip | 无重复写 |
| 跨月数据 | `apply_report` 先 `ensure_month_partition` | 自动建分区后再写 |
| 报告内路径越界 | 登记拒收，原因固定串 | 防止读取 staging 之外的任意文件 |

---

## 7. 安全红线核对

| 红线 | 本设计对应措施 |
| --- | --- |
| 1 CORS | 不修改 CORS 配置 |
| 2 明文密钥 | 新增配置均为非敏感数值/开关，无口令 |
| 3 生产 docs | 不触碰 `docs_enabled` 逻辑 |
| 4 SQL 注入 | 扫描/查询/重试全部使用 SQLAlchemy 表达式或参数绑定；无字符串拼接 SQL |
| 5 模块边界 | 扫描器位于 `app/modules/ops`，不 import `ingest`；`ingest` 不 import `app.modules` |
| 6 审计 fail-closed | 三个查询接口 `require_audit("QUERY")`，先写审计后返回；重试接口 `INGEST_RETRY` 双写 ATTEMPT/SUCCESS |
| 7 日志脱敏 | 日志只输出批次号、来源、计数、异常类型；不输出人员标识、行内容、完整路径 |
| 8 授权单 | P0 只处理接入元数据，不涉及跨部门人员数据查询，无需 `auth_grant` |
| 9 建表方式 | 唯一约束通过 Alembic `0004` 迁移；无 `create_all` |
| 10 ABAC | 不涉及数据范围判定；ops 接口只做角色白名单，且判定在 service 层 |

---

## 8. 测试计划

### 8.1 单元测试（按实际落地）

`tests/ops/test_scanner.py`（新增，12 例）：

- 合法报告入队；`valid=false` 登记拒收；已入队（含 `FAILED=4`）跳过；
- 静默期内跳过；回看窗口外跳过；`full=True` 忽略回看窗口；
- `max_reports` 截断并置 `truncated=True`；
- `clean_path` 越界登记固定原因；坏 JSON 计 `invalid` 且不影响同轮其它报告；
- `enqueue` 抛异常时计 `invalid`；staging 根目录缺失返回全零。

`tests/ops/test_apply_report.py`（补充，`record_rejected_report` 4 例）：

- 无效报告首次登记 `status=6`，计数与 `reject_reason` 正确；
- 原因超长截断到 512；
- 已完成 `status=5` 不降级；
- JSON 损坏返回 `False` 且不提交。

`tests/ops/test_queue.py`（补充）：

- `enqueue` 唯一键冲突回滚后返回既有 `queue_id`；
- `recover_stale_processing` 只回收超时 `PROCESSING` 行（`rowcount=2`）；
- `latest_status` 无行返回 `None`、有行返回现有状态；
- `IngestRejectedError` 路径队列置 `FAILED`。

`tests/ops/test_scheduler.py`（补充）：

- 启用扫描时注册 3 个任务（队列/扫描/分区），禁用时 2 个；
- 扫描任务异常只记类型不抛出；`invalid>0` 记 warning。

`tests/ingest/test_pipeline.py`（补充）：

- `write_report` 原子替换后目标可解析；
- 替换失败时保留旧内容且清理临时文件。

`tests/ops/test_ops_router.py`（新增）：

- 读接口角色矩阵：`sys_admin/security_admin/audit_admin` 放行，`dept_admin/viewer/building_admin` 返回 403；
- 重试接口角色矩阵：仅 `sys_admin/security_admin` 放行，其余 403；
- 403 用例使用「业务 SQL 即失败」的会话桩：越权请求不读取/修改业务表，只写一条 `outcome=REJECTED`、`result_cnt=0` 的拒绝审计；
- 401：三个接口在无会话 Cookie 时返回 401，且不读库、不写审计；
- 审计 fail-closed：审计写失败时三个接口均返回 503 且 `data` 为空（AC-5）；
- 非 FAILED 批次（`status=1/2/3`）重试返回 400「仅失败的批次可重试」，并留痕 `result_cnt=0`；
- 批次未入队、批次不存在分别返回 400 / 404，且均先写审计再抛错；
- 响应体不含 `staging_path`、绝对路径与 `.csv`（AC-8）。

> 剩余缺口：审计 fail-closed 的「事务回滚」路径（重试接口 ATTEMPT 后提交失败）尚未覆盖；
> 跨模块真实数据库联调仍依赖 8.3 脚本。

### 8.2 回归

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy app ingest
uv run lint-imports
uv run pytest
uv run alembic check
```

### 8.3 手工联调（需 Docker 环境）

上述步骤已脚本化：`deploy/scripts/p0-8-integration-check.sh`（P0-8 验收脚本）。

```bash
# 前置：deploy/.env 就绪；staging 对容器用户可写
mkdir -p /data/gams/staging && chown -R 10001:10001 /data/gams/staging
bash deploy/scripts/p0-8-integration-check.sh          # 默认重新构建镜像
SKIP_BUILD=1 bash deploy/scripts/p0-8-integration-check.sh
KEEP=1 bash deploy/scripts/p0-8-integration-check.sh   # 保留测试数据便于排查
```

脚本覆盖：健康检查 → 正常批次入库（真实定时器）→ 重复扫描幂等 → 整批拒收登记 →
失败批次 HTTP 重试与审计（ATTEMPT/SUCCESS/QUERY）→ 陈旧「处理中」重启回收。
仅操作 `p0-8-` 前缀测试数据并默认清理；不修改 `deploy/.env`，不提交任何变更。
`access_time` 固定 2026-12-01 命中分区 `p202612`，跨月执行前需确认目标月分区已预建。

未覆盖（仍需人工或单测）：403 角色校验已在 `tests/ops/test_ops_router.py` 自动化；
审计写失败 fail-closed（AC-5）亦由单测覆盖，脚本仅验证审计成功落库。

对应的手工步骤，便于逐项核对：

1. `docker compose -f deploy/docker-compose.prod.yml up -d`（含 staging 挂载）。
2. 在宿主机 staging 目录放入一份合法 CSV，执行 `python -m ingest ...`。
3. 观察 ≤2 分钟内：`ingest_queue` 出现待处理行 → 变成功；`ingest_batch.status=5`；`access_records` 计数与 `accepted_count` 一致。
4. 放入一份缺列 CSV，确认 `ingest_batch.status=6` 且 ops 接口可查。
5. 停掉 app 前把某行手动改为 `status=2` 且 `updated_at` 早于 30 分钟，重启后确认被回收。

---

## 9. 验收标准

| 编号 | 标准 |
| --- | --- |
| AC-1 | 合法批次无需人工操作，从写入 staging 到 `access_records` 可见 ≤2 个轮询周期 |
| AC-2 | 同一批次重复扫描 / 重复投递，`access_records` 无重复行 |
| AC-3 | 无效批次在 `ingest_batch` 有 `status=6` 记录，`reject_reason` 不含人员标识 |
| AC-4 | 无 staging 读取权限时应用仍可启动，日志只有错误类型与计数 |
| AC-5 | 查询接口审计失败返回 503，且不返回任何批次数据 |
| AC-6 | ops 查询接口对 `viewer` 返回 403；重试接口对 `audit_admin` 返回 403 |
| AC-7 | `alembic upgrade head` 可执行；`alembic check` 无差异；`lint-imports` 通过；`pytest` 全绿 |
| AC-8 | 响应体与日志中不出现绝对 staging 路径与行内容 |

---

## 10. 任务拆分与实施顺序

| 序号 | 任务 | 主要文件 | 依赖 |
| --- | --- | --- | --- |
| P0-1 | `report.json` 原子写 | `ingest/staging/store.py`、`tests/ingest/test_pipeline.py` | 无 |
| P0-2 | 队列唯一约束迁移 + 模型同步（重复 revision 已修复） | `migrations/versions/0004_*.py`、`app/modules/ops/models.py`、`tests/ops/test_queue.py` | 无 |
| P0-3 | `enqueue` 竞态兜底 + 陈旧处理中回收 | `app/modules/ops/queue.py`、`tests/ops/test_queue.py` | P0-2 |
| P0-4 | 拒收批次登记 | `app/modules/ops/service.py`、`tests/ops/test_apply_report.py` | 无 |
| P0-5 | 扫描器与调度任务、启动兜底 | `app/modules/ops/scanner.py`、`scheduler.py`、`app/main.py`、`app/core/config.py`、`.env.example`、`tests/ops/test_scanner.py`、`tests/ops/test_scheduler.py` | P0-1~P0-4 |
| P0-6 | ops 查询与重试接口 | `app/modules/ops/router.py`、`app/main.py`、`tests/ops/test_ops_router.py` | P0-4 |
| P0-7 | 生产编排共享 staging 卷 | `deploy/docker-compose.prod.yml`、`deploy/.env.example` | P0-5 |
| P0-8 | 全量校验与联调验收 | — | 全部 |

实施顺序建议：P0-1 → P0-2 → P0-4 → P0-3 → P0-5 → P0-6 → P0-7 → P0-8。前四项互不阻塞，可并行；P0-5 是主干，必须在前四项完成后落地。

实施状态（2026-12-03）：

- P0-1～P0-7 已完成并落库；`alembic upgrade head` 已到 `0004`，`alembic check` 无差异。
- P0-8 已完成静态与单元验证：`ruff check` / `ruff format --check` / `lint-imports` / `mypy app ingest` / `pytest` 全部通过。
- 未完成项：需 Docker 环境的 8.3 手工联调（`deploy/scripts/p0-8-integration-check.sh` 尚未在部署机实跑）。

---

## 11. 待确认事项

以下事项在本设计中按“保守默认”处理，需在实施前书面确认：

| 编号 | 事项 | 当前默认 |
| --- | --- | --- |
| TBD-P0-1 | 接入进程运行形态：宿主机 cron / 容器 `run --rm` / 数据中心直接写入共享存储 | 方案 A（宿主机路径与容器一致，app 只读挂载） |
| TBD-P0-2 | staging 目录属主与权限（容器 uid 10001 是否可读） | `10001:10001`、`0750` |
| TBD-P0-3 | 回看窗口 72 小时是否覆盖数据中心补传周期 | 72 小时，超期批次由人工回灌 |
| TBD-P0-4 | ops 查询接口是否允许 `audit_admin` 查看批次元数据 | 允许；重试仅 `sys_admin/security_admin` |
| TBD-P0-5 | `reject_reason` 是否对 `audit_admin/dept_admin` 展示 | 仅对 `OPS_READ_ROLES` 展示 |
| TBD-P0-6 | 历史 `ingest_queue` 重复行清理是否需留档后再删 | 先计数留档，再删除重复行 |

---

## 12. 变更记录

| 日期 | 版本 | 变更 |
| --- | --- | --- |
| 2026-12-03 | v1.0 | 初稿：扫描入队、原子写、拒收登记、唯一约束、运维接口、部署卷 |
| 2026-12-03 | v1.1 | 修复 0002 重复 revision（审批留痕迁移改为 0003），P0 迁移编号顺延为 0004 |
| 2026-12-03 | v1.2 | 按实现校准：扫描器签名与字段校验、`record_rejected_report(reason=)`、响应 `queue.*` 嵌套、重试分支语义、迁移链 head=0004、实际测试文件与已知缺口、实施状态 |
| 2026-12-03 | v1.3 | §8.3 增加 `deploy/scripts/p0-8-integration-check.sh` 联调脚本与未覆盖项说明 |
| 2026-12-03 | v1.4 | 新增 `tests/ops/test_ops_router.py`：ops 读/重试接口 403 角色矩阵，缺口收窄 |
| 2026-12-08 | v1.5 | P0-9a：补齐 401、审计 fail-closed（503）、非 FAILED 拒绝重试、未入队/不存在、响应不含 staging 路径等 HTTP 级用例；8.1 缺口仅剩重试事务回滚路径 |
