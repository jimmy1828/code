"""CAS 2.0 客户端最小实现。

安全要点：
- service 固定取自配置，任何从请求带进来的回跳地址都不参与票据校验（防开放重定向）；
- realname/deptname 为 Base64，解码后仍需再按 UTF-8 转码，否则中文会乱码；
- 注销顺序：先销毁本地会话，再跳 CAS logout。

角色与数据范围取自 CAS 返回属性（一期口径，属性名以对接方确认为准）：
- role：sys_admin / security_admin / audit_admin / dept_admin / viewer，缺省按 viewer（最小权限）；
- deptid / buildingid：逗号分隔的部门、楼栋编码，仅作为数据范围声明。
"""

import base64
import binascii
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from defusedxml import ElementTree

from app.core.config import get_settings
from app.core.errors import AuthUnavailableError, InvalidParamError
from app.shared.principal import Principal

DEFAULT_ROLE = "viewer"
ROLE_ATTRIBUTE = "role"
DEPT_ATTRIBUTES = ("deptid", "dept_id")
BUILDING_ATTRIBUTES = ("buildingid", "building_id")


def build_login_url() -> str:
    settings = get_settings()
    service = quote(settings.cas_service, safe="")
    return f"{settings.cas_base_url.rstrip('/')}/login?service={service}"


def build_logout_url() -> str:
    settings = get_settings()
    service = quote(settings.cas_service, safe="")
    return f"{settings.cas_base_url.rstrip('/')}/logout?service={service}"


def build_validate_url(ticket: str) -> str:
    settings = get_settings()
    return (
        f"{settings.cas_base_url.rstrip('/')}/serviceValidate"
        f"?ticket={quote(ticket, safe='')}&service={quote(settings.cas_service, safe='')}"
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


@dataclass(frozen=True, slots=True)
class CasIdentity:
    user_id: str
    attributes: dict[str, str]


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def parse_service_validate(payload: str) -> CasIdentity | None:
    """解析 serviceValidate 响应；认证失败或缺少用户标识时返回 None。

    使用 defusedxml：禁用 DTD 与实体扩展，避免 XXE / 实体膨胀攻击。
    """
    try:
        root = ElementTree.fromstring(payload)
    except (ElementTree.ParseError, ValueError) as exc:
        raise InvalidParamError("CAS 校验响应不是合法 XML") from exc

    success = next(
        (el for el in root.iter() if _local_name(el.tag) == "authenticationSuccess"),
        None,
    )
    if success is None:
        return None

    user_id = ""
    attributes: dict[str, str] = {}
    for el in success:
        name = _local_name(el.tag)
        if name == "user":
            user_id = (el.text or "").strip()
        elif name == "attributes":
            for attr in el:
                attributes[_local_name(attr.tag)] = (attr.text or "").strip()
    if not user_id:
        return None
    return CasIdentity(user_id=user_id, attributes=attributes)


async def validate_ticket(ticket: str) -> CasIdentity | None:
    """向 CAS 校验票据；网络异常按认证服务不可用处理，票据无效返回 None。"""
    settings = get_settings()
    try:
        async with httpx.AsyncClient(
            timeout=settings.cas_timeout_seconds,
            follow_redirects=False,
        ) as client:
            response = await client.get(build_validate_url(ticket))
    except httpx.HTTPError as exc:
        raise AuthUnavailableError() from exc
    if response.status_code != 200:
        raise AuthUnavailableError()
    return parse_service_validate(response.text)


def _split(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(token.strip() for token in value.split(",") if token.strip())


def _first(attributes: dict[str, str], names: tuple[str, ...]) -> str | None:
    for name in names:
        value = attributes.get(name)
        if value:
            return value
    return None


def principal_from_identity(identity: CasIdentity) -> Principal:
    """CAS 属性 → 登录主体；缺失角色按最小权限 viewer。"""
    return Principal(
        user_id=identity.user_id,
        role=identity.attributes.get(ROLE_ATTRIBUTE) or DEFAULT_ROLE,
        dept_ids=_split(_first(identity.attributes, DEPT_ATTRIBUTES)),
        building_ids=_split(_first(identity.attributes, BUILDING_ATTRIBUTES)),
    )
