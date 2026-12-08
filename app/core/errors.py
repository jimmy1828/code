"""统一错误码与异常类型。

错误码约定：HTTP 状态码 * 100 + 序号，便于日志与前端对照。
"""

from enum import IntEnum
from typing import Any


class ErrorCode(IntEnum):
    OK = 0
    INVALID_PARAM = 40001
    NOT_AUTHENTICATED = 40101
    SESSION_EXPIRED = 40102
    PERMISSION_DENIED = 40301
    SCOPE_NOT_ALLOWED = 40302
    GRANT_REQUIRED = 40303
    NOT_FOUND = 40401
    RANGE_TOO_WIDE = 42201
    RESULT_TOO_LARGE = 42202
    INGEST_REJECTED = 42203
    IMPORT_REJECTED = 42204
    INTERNAL_ERROR = 50001
    AUDIT_UNAVAILABLE = 50301
    AUTH_UNAVAILABLE = 50302


class AppError(Exception):
    """业务异常的基类，路由层不捕获，由全局处理器转统一响应。"""

    code: ErrorCode = ErrorCode.INTERNAL_ERROR
    status_code: int = 500
    message: str = "服务内部错误"

    def __init__(self, message: str | None = None, data: Any = None) -> None:
        if message is not None:
            self.message = message
        # 仅放可安全回显的结构化信息（如逐行校验问题），不得包含敏感数据
        self.data = data
        super().__init__(self.message)


class InvalidParamError(AppError):
    code = ErrorCode.INVALID_PARAM
    status_code = 400
    message = "请求参数不合法"


class NotAuthenticatedError(AppError):
    code = ErrorCode.NOT_AUTHENTICATED
    status_code = 401
    message = "未登录或登录已失效"


class NotFoundError(AppError):
    code = ErrorCode.NOT_FOUND
    status_code = 404
    message = "资源不存在"


class PermissionDeniedError(AppError):
    code = ErrorCode.PERMISSION_DENIED
    status_code = 403
    message = "无权执行该操作"


class ScopeNotAllowedError(AppError):
    code = ErrorCode.SCOPE_NOT_ALLOWED
    status_code = 403
    message = "超出本部门/本楼栋的数据范围"


class GrantRequiredError(AppError):
    code = ErrorCode.GRANT_REQUIRED
    status_code = 403
    message = "该操作需要授权单"


class RangeTooWideError(AppError):
    code = ErrorCode.RANGE_TOO_WIDE
    status_code = 422
    message = "查询时间跨度超过上限"


class ResultTooLargeError(AppError):
    code = ErrorCode.RESULT_TOO_LARGE
    status_code = 422
    message = "返回条数超过上限，请缩小查询范围"


class AuditUnavailableError(AppError):
    """fail-closed：审计不可用时必须拒绝返回数据，而不是放行。"""

    code = ErrorCode.AUDIT_UNAVAILABLE
    status_code = 503
    message = "审计服务不可用，本次请求已拒绝"


class IngestRejectedError(AppError):
    """批次未通过校验或干净文件与报告不一致，整批不得入库。"""

    code = ErrorCode.INGEST_REJECTED
    status_code = 422
    message = "批次未通过校验，已整批拒收"


class ImportRejectedError(AppError):
    """人员导入文件未通过校验，整批拒收；`data` 携带逐行问题（不含敏感值）。"""

    code = ErrorCode.IMPORT_REJECTED
    status_code = 422
    message = "导入文件未通过校验，已整批拒收"


class AuthUnavailableError(AppError):
    """统一身份认证服务不可达或返回异常，无法确认身份。"""

    code = ErrorCode.AUTH_UNAVAILABLE
    status_code = 503
    message = "统一身份认证服务暂不可用"
