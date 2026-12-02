"""登录主体依赖：由 CAS 登录中间件写入 request.state.principal。"""

from fastapi import Request

from app.core.errors import NotAuthenticatedError
from app.shared.principal import Principal


def get_current_principal(request: Request) -> Principal:
    principal: Principal | None = getattr(request.state, "principal", None)
    if principal is None:
        raise NotAuthenticatedError()
    return principal
