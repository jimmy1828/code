"""配置红线与 CAS 属性解码测试。"""

import base64

import pytest
from pydantic import ValidationError

from app.auth.cas import build_login_url, decode_cas_attribute
from app.core.config import Settings
from app.core.errors import InvalidParamError


def _prod_settings(**overrides: object) -> Settings:
    kwargs: dict[str, object] = {
        "env": "prod",
        "cas_base_url": "https://cas.example.edu.cn/lyuapServer",
        "cas_service": "https://gams.example.edu.cn/auth/cas/callback",
        "cors_origins": "https://gams.example.edu.cn",
        "web_home_url": "https://gams.example.edu.cn/",
        "db_url": "mysql+asyncmy://gams_app:app_pw@mysql-main:3306/gams",
        "db_url_migration": "mysql+asyncmy://gams_ddl:ddl_pw@mysql-main:3306/gams",
        "audit_db_url": "mysql+asyncmy://audit_writer:writer_pw@mysql-audit:3307/gams_audit",
        "audit_read_db_url": "mysql+asyncmy://audit_reader:reader_pw@mysql-audit:3307/gams_audit",
        "redis_url": "redis://:redis_pw@redis:6379/0",
    }
    kwargs.update(overrides)
    return Settings(**kwargs)


def test_cors_wildcard_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(cors_origins="*")


def test_cors_origin_normalized_and_validated() -> None:
    settings = Settings(cors_origins=" http://127.0.0.1:5173/ ")
    assert settings.cors_origins == "http://127.0.0.1:5173"

    for invalid in (
        "http://*",
        "https://*.example.edu.cn",
        "https://user:pass@gams.example.edu.cn",
        "https://gams.example.edu.cn/path",
        "https://gams.example.edu.cn?x=1",
    ):
        with pytest.raises(ValidationError):
            Settings(cors_origins=invalid)


def test_cas_base_url_must_be_absolute_without_credentials() -> None:
    assert Settings(cas_base_url="https://cas.example.edu.cn/lyuapServer/").cas_base_url == (
        "https://cas.example.edu.cn/lyuapServer"
    )
    for invalid in (
        "/lyuapServer",
        "https://user:pass@cas.example.edu.cn/lyuapServer",
        "https://cas.example.edu.cn/lyuapServer?x=1",
    ):
        with pytest.raises(ValidationError):
            Settings(cas_base_url=invalid)


def test_prod_docs_disabled_and_https_required() -> None:
    settings = _prod_settings()
    assert settings.docs_enabled is False
    assert settings.allowed_origins == ["https://gams.example.edu.cn"]

    for overrides in (
        {"cas_service": "http://cas.example.edu.cn/lyuapServer"},
        {"cas_base_url": "http://cas.example.edu.cn/lyuapServer"},
        {"cors_origins": "http://gams.example.edu.cn"},
        {"cors_origins": "https://gams.example.edu.cn,http://gams.example.edu.cn"},
        {"web_home_url": "http://gams.example.edu.cn/"},
    ):
        with pytest.raises(ValidationError):
            _prod_settings(**overrides)


def test_prod_requires_secret_urls_without_placeholders() -> None:
    for overrides in (
        {"db_url": "mysql+asyncmy://gams_app@mysql-main:3306/gams"},
        {"db_url": "mysql+asyncmy://gams_app:CHANGE_ME_APP_PW@mysql-main:3306/gams"},
        {"db_url_migration": "mysql+asyncmy://:ddl_pw@mysql-main:3306/gams"},
        {"audit_db_url": "mysql+asyncmy://audit_writer@mysql-audit:3307/gams_audit"},
        {"audit_read_db_url": "mysql+asyncmy://audit_reader@mysql-audit:3307/gams_audit"},
        {"redis_url": "redis://redis:6379/0"},
        {"redis_url": "redis://:CHANGE_ME_REDIS_PW@redis:6379/0"},
    ):
        with pytest.raises(ValidationError):
            _prod_settings(**overrides)


def test_cas_service_is_fixed_in_config() -> None:
    url = build_login_url()
    assert (
        "service=http%3A%2F%2Fgams.local%2Fauth%2Fcas%2Fcallback" in url
        or "service=http://gams.local" in url
    )


def test_web_home_url_allows_relative_or_http() -> None:
    assert Settings().web_home_url == "/"
    assert Settings(web_home_url="/access").web_home_url == "/access"
    assert Settings(web_home_url="https://gams.example.edu.cn/").web_home_url == (
        "https://gams.example.edu.cn/"
    )

    with pytest.raises(ValidationError):
        Settings(web_home_url="//evil.example.com")
    with pytest.raises(ValidationError):
        Settings(web_home_url="javascript:alert(1)")


def test_audit_read_url_must_differ_from_writer() -> None:
    url = "mysql+asyncmy://audit_writer:pw@127.0.0.1:3307/gams_audit"
    with pytest.raises(ValidationError):
        Settings(audit_db_url=url, audit_read_db_url=url)


def test_decode_cas_attribute_chinese() -> None:
    encoded = base64.b64encode("王强".encode()).decode("ascii")
    assert decode_cas_attribute(encoded) == "王强"


def test_decode_cas_attribute_empty_and_invalid() -> None:
    assert decode_cas_attribute(None) == ""
    assert decode_cas_attribute("") == ""

    with pytest.raises(InvalidParamError):
        decode_cas_attribute("!!!not-base64!!!")
