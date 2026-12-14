"""审计守卫：数据查询类接口必须先成功写审计，再返回数据（fail-closed）。

使用方式（路由层）：

    @router.get("/persons/{person_id}/records")
    async def list_records(
        records: list[RecordOut],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY"))],
    ) -> dict[str, Any]:
        await audit.record(result_cnt=len(records), target_id=person_id)
        return ok(records)

`await audit.record(...)` 一旦抛出异常，请求直接以 503 结束，数据不会到达前端。
变更类操作：提交前先记 `outcome="ATTEMPT"`（失败即回滚），提交成功后再补记
`outcome="SUCCESS"`；只有 ATTEMPT 而无 SUCCESS，即表示事务未成功提交。
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request

from app.audit.service import AuditEntry, AuditService, SqlAuditService
from app.core.errors import AuditUnavailableError, NotAuthenticatedError
from app.shared.principal import Principal
from app.shared.time import now_local


def get_request_principal(request: Request) -> Principal:
    principal: Principal | None = getattr(request.state, "principal", None)
    if principal is None:
        raise NotAuthenticatedError()
    return principal


def get_audit_service() -> AuditService:
    return SqlAuditService()


class AuditRecorder:
    def __init__(self, entry: AuditEntry, service: AuditService) -> None:
        self._entry = entry
        self._service = service

    async def record(
        self,
        *,
        result_cnt: int | None = None,
        target_id: str | None = None,
        query_cond: str | None = None,
        grant_id: int | None = None,
        outcome: str | None = None,
    ) -> None:
        entry = AuditEntry(
            user_id=self._entry.user_id,
            user_role=self._entry.user_role,
            action=self._entry.action,
            client_ip=self._entry.client_ip,
            outcome=outcome or self._entry.outcome,
            target_id=target_id or self._entry.target_id,
            query_cond=query_cond or self._entry.query_cond,
            result_cnt=result_cnt,
            purpose=self._entry.purpose,
            grant_id=grant_id if grant_id is not None else self._entry.grant_id,
            occurred_at=now_local(),
        )
        try:
            await self._service.write(entry)
        except Exception as exc:
            # fail-closed：任何审计写入失败都必须拒绝本次请求，不做静默降级
            raise AuditUnavailableError() from exc


def require_audit(
    action: str, purpose: str | None = None
) -> Callable[..., Awaitable[AuditRecorder]]:
    """依赖工厂：审计写失败即拒绝请求。"""

    async def dependency(
        request: Request,
        principal: Annotated[Principal, Depends(get_request_principal)],
        service: Annotated[AuditService, Depends(get_audit_service)],
    ) -> AuditRecorder:
        client_ip = request.client.host if request.client else "unknown"
        return AuditRecorder(
            AuditEntry(
                user_id=principal.user_id,
                user_role=principal.role,
                action=action,
                client_ip=client_ip,
                purpose=purpose,
            ),
            service,
        )

    return dependency


def recorder_for(
    principal: Principal,
    *,
    action: str,
    client_ip: str,
    service: AuditService,
    purpose: str | None = None,
) -> AuditRecorder:
    """登录回调等中间件不注入主体的场景：手工构造记录器，写入失败同样 fail-closed。"""
    return AuditRecorder(
        AuditEntry(
            user_id=principal.user_id,
            user_role=principal.role,
            action=action,
            client_ip=client_ip,
            purpose=purpose,
        ),
        service,
    )
