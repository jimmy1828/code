# 生产镜像：uv 多阶段构建，仅安装生产依赖，非 root 运行
# 构建上下文为仓库根目录：
#   docker build -f deploy/Dockerfile -t gams-app:0.1.0 .

ARG PYTHON_VERSION=3.12
# uv.lock 为 revision 3，需 uv >= 0.6；锁文件更新后按需同步升级
ARG UV_VERSION=0.6.17

# ---------- 构建阶段 ----------
FROM python:${PYTHON_VERSION}-slim AS builder

ARG UV_VERSION
RUN pip install --no-cache-dir "uv==${UV_VERSION}"

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /build

# 先只拷依赖清单，依赖层可缓存；AGENTS.md 是 pyproject 的 readme，构建 wheel 时必需
COPY pyproject.toml uv.lock AGENTS.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY ingest ./ingest
COPY migrations ./migrations
COPY alembic.ini ./
# 非 editable 安装：运行时直接从 venv 导入，不依赖源码目录
RUN uv sync --frozen --no-dev --no-editable

# ---------- 运行阶段 ----------
FROM python:${PYTHON_VERSION}-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}" \
    GAMS_INGEST_STAGING_DIR=/data/gams/staging

# 固定 uid/gid，便于宿主机挂载卷授权；不使用 root 运行
RUN groupadd --gid 10001 gams \
    && useradd --uid 10001 --gid gams --no-create-home --shell /usr/sbin/nologin gams \
    && mkdir -p /data/gams/staging \
    && chown -R gams:gams /data/gams

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY migrations ./migrations
COPY alembic.ini ./
COPY --chmod=0755 deploy/docker-entrypoint.sh /usr/local/bin/gams-entrypoint

USER gams

EXPOSE 8000

# 存活探针：/healthz 不访问数据库、不写审计
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

# 默认启动 API；迁移等一次性任务复用 builder 阶段（见 compose 的 migrate 服务）
ENTRYPOINT ["/usr/local/bin/gams-entrypoint"]