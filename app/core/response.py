"""统一响应包裹：{code, message, data, trace_id}。"""

from typing import Any

from app.core.errors import AppError, ErrorCode


def envelope(
    code: int,
    message: str,
    data: Any = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    return {"code": int(code), "message": message, "data": data, "trace_id": trace_id}


def ok(data: Any = None, trace_id: str | None = None) -> dict[str, Any]:
    return envelope(ErrorCode.OK, "成功", data, trace_id)


def fail(error: AppError, trace_id: str | None = None) -> dict[str, Any]:
    return envelope(error.code, error.message, error.data, trace_id)
