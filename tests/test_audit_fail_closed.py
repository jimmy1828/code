"""审计 fail-closed 测试：审计写失败必须拒绝返回数据。"""

import pytest

from app.audit.deps import AuditRecorder
from app.audit.service import AuditEntry, AuditService
from app.core.errors import AuditUnavailableError


class RecordingAudit:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def write(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class BrokenAudit:
    async def write(self, entry: AuditEntry) -> None:
        raise RuntimeError("audit db down")


def _recorder(service: AuditService) -> AuditRecorder:
    return AuditRecorder(
        AuditEntry(user_id="U1001", user_role="operator", action="QUERY", client_ip="10.0.0.8"),
        service,
    )


async def test_audit_failure_blocks_request() -> None:
    recorder = _recorder(BrokenAudit())

    with pytest.raises(AuditUnavailableError) as exc_info:
        await recorder.record(result_cnt=10, target_id="P2026001")

    assert exc_info.value.status_code == 503


async def test_audit_success_records_metadata_only() -> None:
    service = RecordingAudit()
    recorder = _recorder(service)

    await recorder.record(result_cnt=3, target_id="P2026001")

    assert len(service.entries) == 1
    entry = service.entries[0]
    assert entry.user_id == "U1001"
    assert entry.action == "QUERY"
    assert entry.result_cnt == 3
    assert entry.target_id == "P2026001"
    assert entry.query_cond is None
    assert entry.occurred_at is not None
