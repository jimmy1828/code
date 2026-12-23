"""部署资产静态验收：编排、反向代理、初始化 SQL 与配置模板的一致性闸门。

不依赖 Docker，可在本地与 CI 运行，防止部署配置随代码演进漂移：
主库/审计库物理隔离、审计只追加、生产关闭接口文档、客户端 IP 不可伪造。
运行时验收（容器健康、迁移、静态资源、审计 fail-closed）见
deploy/scripts/prod-acceptance-check.sh。
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.audit.models import AuditLog

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
COMPOSE_PROD = DEPLOY / "docker-compose.prod.yml"
NGINX_CONF = DEPLOY / "nginx" / "gams.conf"
ENV_EXAMPLE = DEPLOY / ".env.example"
DOCKERFILE = DEPLOY / "Dockerfile"
ENTRYPOINT = DEPLOY / "docker-entrypoint.sh"
AUDIT_INIT_DEV = DEPLOY / "mysql" / "audit-init.sql"
AUDIT_INIT_PROD = DEPLOY / "mysql" / "audit-init.prod.sh"
MAIN_INIT_PROD = DEPLOY / "mysql" / "main-init.prod.sh"

NGINX_IP = "10.77.0.10"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _active_text(path: Path) -> str:
    """去掉注释行后的配置文本，避免“只在注释里写了”也算通过。"""
    lines = _text(path).splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def _services() -> dict[str, Any]:
    data: Any = yaml.safe_load(_text(COMPOSE_PROD))
    assert isinstance(data, dict)
    services: Any = data["services"]
    assert isinstance(services, dict)
    return services


def _audit_columns(sql: str) -> set[str]:
    body = sql.split("CREATE TABLE IF NOT EXISTS audit_log (", 1)[1]
    body = re.split(r"\n\)", body, maxsplit=1)[0]
    columns: set[str] = set()
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith(("--", "PRIMARY", "KEY", "UNIQUE", "INDEX", "CONSTRAINT")):
            continue
        columns.add(line.split()[0].rstrip(","))
    return columns


def _grant_for(sql: str, account: str) -> str:
    grants = [
        line.strip()
        for line in sql.splitlines()
        if line.strip().upper().startswith("GRANT") and f"'{account}'@" in line
    ]
    assert len(grants) == 1, f"{account} 应只有一条授权，实际：{grants}"
    return grants[0]


def test_compose_declares_full_topology() -> None:
    assert {"app", "migrate", "nginx", "mysql-main", "mysql-audit", "redis"} <= set(_services())


def test_audit_db_is_a_separate_instance() -> None:
    services = _services()
    main, audit = services["mysql-main"], services["mysql-audit"]
    assert main["container_name"] != audit["container_name"]
    assert main["volumes"] != audit["volumes"]
    # 数据库与缓存只能在内网被访问，不得发布到宿主机端口
    assert not main.get("ports")
    assert not audit.get("ports")
    assert not services["redis"].get("ports")


def test_startup_order_runs_migrations_before_app() -> None:
    services = _services()
    depends = services["app"]["depends_on"]
    assert depends["migrate"]["condition"] == "service_completed_successfully"
    assert depends["mysql-audit"]["condition"] == "service_healthy"
    assert services["nginx"]["depends_on"]["app"]["condition"] == "service_healthy"
    assert services["migrate"]["entrypoint"] == ["/opt/venv/bin/alembic"]
    assert services["migrate"]["command"] == ["upgrade", "head"]


def test_app_runs_non_root_read_only() -> None:
    app = _services()["app"]
    assert app["read_only"] is True
    assert "ALL" in app["cap_drop"]
    assert "no-new-privileges:true" in app["security_opt"]


def test_every_service_rotates_logs_and_blocks_privilege_escalation() -> None:
    for name, service in _services().items():
        assert service["logging"]["options"]["max-size"] == "10m", name
        assert service["logging"]["options"]["max-file"] == "3", name
        assert "no-new-privileges:true" in service["security_opt"], name


def test_trusted_proxy_is_the_nginx_static_address() -> None:
    services = _services()
    nginx_ip = services["nginx"]["networks"]["gams-internal"]["ipv4_address"]
    forwarded = services["app"]["environment"]["GAMS_FORWARDED_ALLOW_IPS"]
    assert nginx_ip == NGINX_IP == forwarded
    assert forwarded != "*"


def test_compose_never_hardcodes_credentials() -> None:
    for line in _text(COMPOSE_PROD).splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        match = re.match(r"^[A-Z0-9_]*(?:PASSWORD|_PW):\s*(\S.*)$", stripped)
        if match is not None:
            assert match.group(1).startswith("${"), stripped
    assert "IDENTIFIED BY" not in _text(COMPOSE_PROD)


def test_interpolation_variables_exist_in_env_example() -> None:
    referenced = set(re.findall(r"\$\{([A-Z0-9_]+)", _text(COMPOSE_PROD)))
    defined = set(re.findall(r"^([A-Z0-9_]+)=", _text(ENV_EXAMPLE), re.MULTILINE))
    assert referenced
    assert referenced <= defined


def test_nginx_blocks_api_docs() -> None:
    conf = _active_text(NGINX_CONF)
    assert re.search(r"location ~ \^/\(docs\|redoc\|openapi\\\.json\)\$", conf)
    assert "return 404;" in conf


def test_nginx_serves_spa_and_caches_hashed_assets() -> None:
    conf = _active_text(NGINX_CONF)
    assert "server app:8000;" in conf
    assert "try_files $uri $uri/ /index.html;" in conf
    assert "expires 1y;" in conf
    assert "location = /index.html" in conf


def test_nginx_access_log_excludes_query_string() -> None:
    conf = _active_text(NGINX_CONF)
    assert "access_log /var/log/nginx/gams.access.log gams;" in conf
    assert "$request_uri" not in conf
    assert "$args" not in conf


def test_nginx_overwrites_client_address_headers() -> None:
    conf = _active_text(NGINX_CONF)
    assert re.search(r"proxy_set_header\s+X-Real-IP\s+\$remote_addr;", conf)
    assert re.search(r"proxy_set_header\s+X-Forwarded-For\s+\$remote_addr;", conf)
    assert "$proxy_add_x_forwarded_for" not in conf


def test_nginx_sets_baseline_security_headers() -> None:
    conf = _active_text(NGINX_CONF)
    assert "X-Content-Type-Options nosniff" in conf
    assert "X-Frame-Options DENY" in conf
    assert "Referrer-Policy no-referrer" in conf


def test_nginx_image_installs_gams_conf_as_default_server() -> None:
    """Dockerfile 的 COPY 不支持 :ro 后缀，写错会生成 default.conf:ro 导致站点配置不生效。"""
    dockerfile = _text(DEPLOY / "nginx" / "Dockerfile")
    copy_lines = [
        line.strip() for line in dockerfile.splitlines() if line.strip().startswith("COPY ")
    ]
    assert any(line.endswith("/etc/nginx/conf.d/default.conf") for line in copy_lines), copy_lines
    assert not [line for line in copy_lines if line.endswith(":ro")], copy_lines


@pytest.mark.parametrize("path", [AUDIT_INIT_DEV, AUDIT_INIT_PROD], ids=["dev", "prod"])
def test_audit_table_covers_orm_columns(path: Path) -> None:
    assert set(AuditLog.__table__.columns.keys()) <= _audit_columns(_text(path))


@pytest.mark.parametrize("path", [AUDIT_INIT_DEV, AUDIT_INIT_PROD], ids=["dev", "prod"])
def test_audit_accounts_are_minimal_privilege(path: Path) -> None:
    sql = _text(path)
    assert _grant_for(sql, "audit_writer").startswith("GRANT INSERT")
    assert _grant_for(sql, "audit_reader").startswith("GRANT SELECT")


@pytest.mark.parametrize("path", [AUDIT_INIT_DEV, AUDIT_INIT_PROD], ids=["dev", "prod"])
def test_audit_table_is_append_only(path: Path) -> None:
    sql = _text(path)
    assert "BEFORE UPDATE ON audit_log" in sql
    assert "BEFORE DELETE ON audit_log" in sql
    assert sql.count("SIGNAL SQLSTATE '45000'") >= 2


def test_prod_audit_passwords_come_from_environment() -> None:
    sql = _text(AUDIT_INIT_PROD)
    assert "IDENTIFIED BY '${GAMS_PROD_AUDIT_WRITER_PW}'" in sql
    assert "IDENTIFIED BY '${GAMS_PROD_AUDIT_READER_PW}'" in sql
    assert re.search(r"IDENTIFIED BY '(?!\$\{)", sql) is None


def test_main_app_account_has_no_ddl() -> None:
    sql = _text(MAIN_INIT_PROD)
    app_grant = _grant_for(sql, "gams_app").replace(",", " ").split()
    assert app_grant[:2] == ["GRANT", "SELECT"]
    assert not {"CREATE", "ALTER", "DROP"} & set(app_grant)

    ddl_grant = _grant_for(sql, "gams_ddl").replace(",", " ").split()
    assert {"CREATE", "ALTER", "DROP"} <= set(ddl_grant)


def test_env_example_keeps_production_red_lines() -> None:
    env = _text(ENV_EXAMPLE)
    values = dict(re.findall(r"^([A-Z0-9_]+)=(.*)$", env, re.MULTILINE))
    assert values["GAMS_ENV"] == "prod"
    assert "*" not in values["GAMS_CORS_ORIGINS"]
    assert values["GAMS_CAS_SERVICE"].startswith("https://")
    assert "CHANGE_ME" in values["GAMS_PROD_AUDIT_WRITER_PW"]

    required = {
        "GAMS_DB_URL",
        "GAMS_DB_URL_MIGRATION",
        "GAMS_AUDIT_DB_URL",
        "GAMS_AUDIT_READ_DB_URL",
        "GAMS_REDIS_URL",
        "GAMS_CAS_BASE_URL",
        "GAMS_CAS_SERVICE",
    }
    assert required <= set(values)


def test_runtime_image_is_non_root_and_health_checked() -> None:
    dockerfile = _text(DOCKERFILE)
    assert re.search(r"^USER\s+gams$", dockerfile, re.MULTILINE)
    assert "HEALTHCHECK" in dockerfile
    assert "create_all" not in dockerfile

    entrypoint = _text(ENTRYPOINT)
    assert "--forwarded-allow-ips" in entrypoint
    assert "GAMS_FORWARDED_ALLOW_IPS" in entrypoint
    # 访问日志会打印完整请求行（含 keyword 姓名、CAS ticket），必须关闭，由 Nginx 记 $uri
    assert "--no-access-log" in entrypoint


def test_build_context_excludes_secrets_and_artifacts() -> None:
    dockerignore = _text(ROOT / ".dockerignore")
    for pattern in ("deploy/.env", "frontend/node_modules/", "frontend/dist/", ".venv/"):
        assert pattern in dockerignore, pattern
    assert "deploy/.env" in _text(ROOT / ".gitignore")


def test_app_and_migrate_do_not_receive_root_credentials() -> None:
    """长驻 app 容器不得持有数据库 root 口令，否则可绕过审计库只追加约束。"""
    services = _services()
    for name in ("app", "migrate"):
        service = services[name]
        assert "env_file" not in service, name
        env = service["environment"]
        assert isinstance(env, dict) and env, name
        assert not [key for key in env if key.startswith("GAMS_PROD_")], name
        # 分区 DDL 需要迁移账号连接串
        assert env["GAMS_DB_URL_MIGRATION"].startswith("${"), name


def test_staging_volume_follows_configured_path() -> None:
    volumes = _services()["app"]["volumes"]
    # 宿主机与容器内路径都跟随 GAMS_INGEST_STAGING_DIR，且只读挂载
    staging = "${GAMS_INGEST_STAGING_DIR:-/data/gams/staging}"
    assert any(item == f"{staging}:{staging}:ro" for item in volumes), volumes


def test_runtime_acceptance_covers_audit_guarantees() -> None:
    script = _text(DEPLOY / "scripts" / "prod-acceptance-check.sh")
    assert "set -euo pipefail" in script
    for marker in (
        "alembic check",
        "@@server_uuid",
        "audit_writer SELECT",
        "audit_reader INSERT",
        "fail-closed",
        "client_ip",
    ):
        assert marker in script, marker
    # 注入 Redis 会话后必须带 Cookie 请求，否则所有查询都会 401
    assert "Cookie: ${session_cookie}=${TOKEN}" in script
    assert "http_code_as_session" in script
    assert "http_status_as_session" in script


@pytest.mark.parametrize(
    "script_name",
    ["prod-acceptance-check.sh", "p0-8-integration-check.sh"],
)
def test_acceptance_scripts_use_utf8mb4_for_chinese_seed_data(script_name: str) -> None:
    script = _text(DEPLOY / "scripts" / script_name)
    assert "mysql-main mysql --default-character-set=utf8mb4" in script
    assert "mysql-audit mysql --default-character-set=utf8mb4" in script


def test_p0_8_integration_check_is_repeatable_and_checks_seed_encoding() -> None:
    script = _text(DEPLOY / "scripts" / "p0-8-integration-check.sh")
    # raw_row_id 是流水幂等键，前缀必须按 RUN_ID 变化，否则历史数据会导致重跑写入 0 条
    for prefix in ("P08V", "P08X", "P08R", "P08S"):
        assert f'"{prefix}${{RUN_ID}}"' in script
    # 中文种子必须按 utf8mb4 正确落库，而不是只断言 ID/计数
    assert "name='P0-8联调甲'" in script
