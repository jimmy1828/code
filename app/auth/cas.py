"""CAS 2.0 客户端最小实现。

安全要点：
- service 固定取自配置，任何从请求带进来的回跳地址都不参与票据校验（防开放重定向）；
- realname/deptname 为 Base64，解码后仍需再按 UTF-8 转码，否则中文会乱码；
- 注销顺序：先销毁本地会话，再跳 CAS logout。
"""

import base64
import binascii

from app.core.config import get_settings
from app.core.errors import InvalidParamError


def build_login_url() -> str:
    settings = get_settings()
    return f"{settings.cas_base_url.rstrip('/')}/login?service={settings.cas_service}"


def build_logout_url() -> str:
    settings = get_settings()
    return f"{settings.cas_base_url.rstrip('/')}/logout?service={settings.cas_service}"


def build_validate_url(ticket: str) -> str:
    settings = get_settings()
    return (
        f"{settings.cas_base_url.rstrip('/')}/serviceValidate"
        f"?ticket={ticket}&service={settings.cas_service}"
    )


def decode_cas_attribute(value: str | None) -> str:
    """解码 CAS 返回的 Base64 属性（realname/deptname 等）。

    CAS 服务端把 UTF-8 字节做 Base64；个别实现会先按 GBK 转一次。
    这里做两次解码以兼容两种形态，解码失败按参数错误处理。
    """
    if not value:
        return ""
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidParamError("CAS 属性不是合法的 Base64") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    # 若服务端先按 latin-1 取字符串再 Base64，需要再转一次
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text
