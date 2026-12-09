"""CAS 登录入口、回调与注销。

- `/auth/login`：302 到 CAS 登录页（service 来自配置，不接受请求参数）；
- `/auth/cas/callback`：校验票据 → 建会话 → 下发 HttpOnly Cookie → 302 回系统首页
  （配置 `web_home_url`；显式要求 JSON 的程序化调用保留原 JSON 响应）；
- `/auth/logout`：先销毁本地会话，再 302 到 CAS logout。
"""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from app.auth.cas import (
    build_login_url,
    build_logout_url,
    principal_from_identity,
    validate_ticket,
)
from app.auth.deps import get_current_principal
from app.auth.session import SessionStore
from app.core.config import get_settings
from app.core.errors import NotAuthenticatedError
from app.core.response import ok
from app.shared.principal import Principal

router = APIRouter(prefix="/auth", tags=["auth"])


def get_store(request: Request) -> SessionStore:
    return cast(SessionStore, request.app.state.session_store)


SessionDep = Annotated[SessionStore, Depends(get_store)]


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return value if isinstance(value, str) else None


def _wants_json(request: Request) -> bool:
    """仅当调用方显式要求时才返回 JSON，浏览器默认走 302 回系统首页。"""
    if request.query_params.get("format") == "json":
        return True
    accept = request.headers.get("accept", "")
    return "application/json" in accept and "text/html" not in accept


@router.get("/login")
async def login() -> RedirectResponse:
    return RedirectResponse(build_login_url(), status_code=302)


@router.get("/cas/callback")
async def cas_callback(
    request: Request,
    store: SessionDep,
    ticket: Annotated[str, Query(min_length=1)],
) -> Response:
    identity = await validate_ticket(ticket)
    if identity is None:
        raise NotAuthenticatedError("票据无效或已过期")

    principal = principal_from_identity(identity)
    session_id = await store.create(principal)

    settings = get_settings()
    if _wants_json(request):
        response: Response = JSONResponse(
            ok(
                {
                    "user_id": principal.user_id,
                    "role": principal.role,
                    "dept_ids": list(principal.dept_ids),
                    "building_ids": list(principal.building_ids),
                },
                trace_id=_trace_id(request),
            )
        )
    else:
        response = RedirectResponse(settings.web_home_url, status_code=302)
    response.set_cookie(
        settings.session_cookie_name,
        session_id,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.env == "prod",
        samesite="lax",
        path="/",
    )
    return response


@router.get("/me")
async def me(
    request: Request,
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> dict[str, object]:
    return ok(
        {
            "user_id": principal.user_id,
            "role": principal.role,
            "dept_ids": list(principal.dept_ids),
            "building_ids": list(principal.building_ids),
        },
        trace_id=_trace_id(request),
    )


@router.post("/logout")
async def logout(request: Request, store: SessionDep) -> Response:
    settings = get_settings()
    session_id = request.cookies.get(settings.session_cookie_name)
    if session_id:
        await store.destroy(session_id)
    response = RedirectResponse(build_logout_url(), status_code=302)
    response.delete_cookie(settings.session_cookie_name, path="/")
    return response
