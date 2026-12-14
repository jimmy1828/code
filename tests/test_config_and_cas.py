"""配置红线与 CAS 属性解码测试。"""

import base64

import pytest
from pydantic import ValidationError

from app.auth.cas import build_login_url, decode_cas_attribute
from app.core.config import Settings
from app.core.errors import InvalidParamError


def test_cors_wildcard_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(cors_origins="*")


def test_prod_docs_disabled_and_https_required() -> None:
    settings = Settings(env="prod", cas_service="https://cas.example.edu.cn/lyuapServer")
    assert settings.docs_enabled is False

    with pytest.raises(ValidationError):
        Settings(env="prod", cas_service="http://cas.example.edu.cn/lyuapServer")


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
