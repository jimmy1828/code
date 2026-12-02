"""会话中间件：从 Cookie 取会话号，读取主体并写入 request.state.principal。

只做"读"，不做"判"：是否放行由路由依赖决定。Redis 不可用时按未登录处理
（fail-closed），并只记录异常类型，不输出会话号与主体信息。
"""

import logging

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

from app.auth.session import SessionStore

logger = logging.getLogger("gams.auth")

SKIP_PATHS = frozenset(
    {"/healthz", "/docs", "/redoc", "/openapi.json", "/auth/login", "/auth/cas/callback"}
)


class SessionMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, *, store: SessionStore, cookie_name: str) -> None:
        super().__init__(app)
        self._store = store
        self._cookie_name = cookie_name

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path in SKIP_PATHS:
            return await call_next(request)

        session_id = request.cookies.get(self._cookie_name)
        if session_id:
            principal = None
            try:
                principal = await self._store.load(session_id)
            except Exception as exc:  # 存储故障按未登录处理，不泄露细节
                logger.warning("会话读取失败 type=%s", type(exc).__name__)
            if principal is not None:
                request.state.principal = principal

        return await call_next(request)
