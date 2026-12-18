# AGENTS.md — 高校门禁信息综合管理系统（GAMS）

本文件面向所有参与本仓库的开发者与 AI 编码代理，属于强制约束，优先于个人习惯。

## 1. 技术栈（不得替换）

Python 3.12 + FastAPI 0.115 + SQLAlchemy 2.0（async）+ asyncmy + Alembic + Pydantic v2 + Casbin，
依赖用 uv 管理并提交 `uv.lock`；MySQL 8.0.36 + Redis 7.2 + APScheduler；前端 Vue3 + Vite + Element Plus + ECharts；
部署 Docker Compose + Nginx。

不做：微服务、消息队列、Kubernetes、Elasticsearch、ClickHouse、分库分表、人脸图片存储、人脸比对算法。

## 2. 十条安全红线（评审必查，违反即打回）

1. 禁止 `allow_origins=["*"]`，CORS 必须使用配置中的显式白名单。
2. 禁止在代码、配置、日志中写入明文密钥/口令；一律走环境变量，仓库只留 `.env.example`。
3. 禁止在生产环境开启 `debug`、`/docs`、`/redoc`、`/openapi.json`。
4. 禁止字符串拼接 SQL；必须参数化，批量写入只允许参数化 `executemany`。
5. 禁止跨业务模块 import 其他模块的 ORM 模型（`app/modules/*` 相互独立），跨模块协作走 `app/shared` 或服务层接口。
6. 禁止绕过审计：数据查询类接口必须先成功写入审计（fail-closed），审计写失败即拒绝返回数据。
7. 禁止在日志、异常信息、URL 中输出证件号、人脸特征值、完整行踪轨迹；只允许输出 ID 与计数。
8. 禁止未获授权单（`auth_grant`）执行跨部门查询、批量导出、短时连续多人查询。
9. 禁止使用 `Base.metadata.create_all()`；表结构变更只能通过 Alembic 迁移。
10. 禁止把 ABAC 阈值下放到路由层，数据范围判定只能在 service 层执行。

## 3. 模块边界

```
app/main.py           应用装配（路由、中间件、异常处理），不写业务逻辑
app/core/             配置、数据库连接、统一响应、错误码
app/shared/           跨模块共享的 Base、类型、时间工具
app/audit/            审计库连接、审计模型、fail-closed 写入器（独立实例 3307）
app/auth/             CAS 2.0 客户端、会话与本地权限
app/modules/person    persons / face_ref / consent
app/modules/access    access_records（分区大表）/ access_points
app/modules/ops       ingest_batch / ingest_queue / 分区维护
app/modules/admin     auth_grant / 系统配置
app/modules/diagnose  故障归属判定（只读，复用其他模块服务接口）
ingest/               独立接入进程：adapters / staging / validate / reconcile
contracts/            数据契约（对外，数据中心与业务部门共同遵守）
migrations/           Alembic 迁移
deploy/               Compose 编排、审计库初始化 SQL、Nginx 配置
```

依赖方向：`main → modules → auth/audit → core → shared`，由 import-linter 强制。
`ingest/` 只允许依赖 `core`、`shared`、`contracts` 中的约束，不允许 import `app.modules`。

## 4. 常用命令

```bash
uv sync                        # 安装依赖（含 dev）
uv run uvicorn app.main:app --reload --port 8000
uv run alembic upgrade head    # 建表（禁止 create_all）
uv run alembic check           # 校验模型与迁移一致
uv run ruff check .            # 静态检查
uv run ruff format --check .
uv run mypy app ingest         # 严格类型检查
uv run lint-imports            # 模块边界
uv run pytest                  # 单元测试（自带覆盖率，整体低于 70% 即失败）
uv run coverage report --include="app/auth/*,app/audit/*" --fail-under=90   # auth/audit 覆盖率门禁（需先跑 pytest）
cd frontend && npm test        # 前端单元测试（vitest：http 解包 / auth store / 路由能力守卫）
cd frontend && npm run build   # 前端类型检查（vue-tsc）与打包
uv run pip-audit               # 依赖漏洞
docker compose -f deploy/docker-compose.dev.yml up -d   # 本地 MySQL/Redis
```

## 5. 数据与审计约定

- 主库 `gams`（3306）、审计库 `gams_audit`（3307，独立实例）物理隔离。
- 审计账号：`audit_writer` 仅 INSERT，`audit_reader` 仅 SELECT；触发器阻断 UPDATE/DELETE。
- 审计仅记元数据（谁、何时、查了什么条件、返回多少条、依据哪张授权单），不记返回内容，保留≥3 年。
- 通行流水按月 RANGE 分区，主键必须含 `access_time`；分区由定时任务预创建，禁止手工 `create_all`。
- 所有时间字段以 `Asia/Shanghai` 本地时间写入，接入层负责时区归一。
- 字段含义以 `contracts/` 为准；契约中标注「待确认」的项不得自行拍定，必须书面确认后再改代码。

## 6. 编码约定

- 路由层只做参数校验与编排；事务与业务规则在 service 层。
- 统一响应包裹（`code/message/data/trace_id`），错误码集中定义，不允许散落魔法字符串。
- 公共函数必须有类型注解，mypy `--strict` 下禁止裸 `# type: ignore`（需写明原因）。
- 新增数据集字段必须同时更新 `contracts/` 与迁移脚本，并在变更记录中注明生效日期。
