"""全局配置：全部来自环境变量，禁止在代码中硬编码任何密钥。"""

from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GAMS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: Literal["dev", "test", "prod"] = "dev"

    db_url: str
    db_url_migration: str
    audit_db_url: str
    # 审计查询使用独立只读账号（audit_reader），与写入账号物理分离
    audit_read_db_url: str
    redis_url: str

    # 逗号分隔的显式来源白名单
    cors_origins: str = ""

    cas_base_url: str
    cas_service: str
    cas_timeout_seconds: float = 5.0

    # 认证成功后回到的系统首页：站内相对路径（默认 /）或显式绝对地址
    web_home_url: str = "/"

    # 会话：Redis 存储，Cookie 只放随机会话号；生产强制 Secure
    session_ttl_seconds: int = 8 * 3600
    session_cookie_name: str = "gams_session"

    abac_max_span_days: int = 31
    abac_max_rows: int = 500

    ingest_staging_dir: str = "/data/gams/staging"
    ingest_window_start: str = "22:00"
    ingest_window_end: str = "06:00"

    # staging 扫描入队：周期、回看窗口（0 表示不按时间过滤）、静默期与单轮上限
    ingest_scan_enabled: bool = True
    ingest_scan_interval_seconds: int = 60
    ingest_scan_lookback_hours: int = 72
    ingest_scan_settle_seconds: int = 30
    ingest_scan_max_reports: int = 200
    ingest_stale_processing_minutes: int = 30

    @field_validator("cors_origins")
    @classmethod
    def _no_wildcard_origin(cls, value: str) -> str:
        origins = [item.strip() for item in value.split(",") if item.strip()]
        if "*" in origins:
            raise ValueError("CORS 禁止使用通配符 *，必须配置显式来源白名单")
        return ",".join(origins)

    @field_validator("cas_service")
    @classmethod
    def _cas_service_absolute(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("CAS service 必须是配置中写死的绝对地址，禁止由请求参数决定")
        return value

    @field_validator("web_home_url")
    @classmethod
    def _web_home_url_safe(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme:
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("登录后跳转地址只允许 http/https 绝对地址或站内相对路径")
            return value
        if not value.startswith("/") or value.startswith("//"):
            raise ValueError("登录后跳转地址只允许 http/https 绝对地址或站内相对路径")
        return value

    @field_validator(
        "abac_max_span_days",
        "abac_max_rows",
        "session_ttl_seconds",
        "ingest_scan_interval_seconds",
        "ingest_scan_settle_seconds",
        "ingest_scan_max_reports",
        "ingest_stale_processing_minutes",
    )
    @classmethod
    def _positive_limit(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("ABAC 阈值、会话有效期与接入扫描参数必须为正整数")
        return value

    @field_validator("ingest_scan_lookback_hours")
    @classmethod
    def _non_negative_hours(cls, value: int) -> int:
        if value < 0:
            raise ValueError("接入扫描回看窗口必须为非负整数")
        return value

    @model_validator(mode="after")
    def _prod_requires_https_service(self) -> "Settings":
        if self.env == "prod" and not self.cas_service.startswith("https://"):
            raise ValueError("生产环境 CAS service 必须使用 https")
        return self

    @model_validator(mode="after")
    def _audit_read_is_not_writer(self) -> "Settings":
        if self.audit_read_db_url == self.audit_db_url:
            raise ValueError("审计查询必须使用只读账号，禁止复用 audit_writer 连接串")
        return self

    @property
    def allowed_origins(self) -> list[str]:
        return [item for item in self.cors_origins.split(",") if item]

    @property
    def docs_enabled(self) -> bool:
        """生产环境关闭 /docs、/redoc、/openapi.json。"""
        return self.env != "prod"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
