"""人员域服务接口：跨模块只能通过这些函数协作，不直接引用 ORM 模型。

数据范围（ABAC）与授权单判定全部在本层完成；路由层只做参数解析与审计编排。
返回值一律不含 `cert_hash`，人脸特征只允许返回引用状态，不返回本体。
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.policy_service import require_capability
from app.core.errors import (
    AppError,
    GrantRequiredError,
    ImportRejectedError,
    InvalidParamError,
    NotFoundError,
    PermissionDeniedError,
    ResultTooLargeError,
    ScopeNotAllowedError,
)
from app.modules.person.clean import CleaningPlan, plan_cleaning
from app.modules.person.import_csv import PersonImportRow, parse_persons_csv
from app.modules.person.reconcile import (
    ReconcileResult,
    count_person_rows,
    reconcile_counts,
)
from app.modules.person.transform import transform_persons_csv
from app.modules.person.validate import PersonRecord, validate_rows
from app.shared.principal import Principal
from app.shared.privacy import mask_name_for, masked_name
from app.shared.roles import GLOBAL_ROLES

MAX_PAGE_SIZE = 50
DEFAULT_PAGE_SIZE = 20
MIN_KEYWORD_LEN = 2
MAX_KEYWORD_LEN = 64
# 批量导出：单次最多 10000 行，且必须持有覆盖全部范围的导出授权单（grant_type=2）
MAX_EXPORT_ROWS = 10000
# 数据质量巡检：单次最多扫描 5 万行（与导入单批上限一致），避免全表扫描拖垮主库
MAX_VALIDATION_ROWS = 50000
# 数据清洗同样限制单次扫描行数，执行前先预览；超出请按部门分批
MAX_CLEANING_ROWS = 50000
# 预览/执行报告最多回显的问题与变更条数，避免响应体被大表撑爆
MAX_CLEANING_REPORT_ITEMS = 200
# 转换预览同样限制问题条数
MAX_TRANSFORM_REPORT_ITEMS = 200
# 部门编码同时会进入下载文件名，限定安全字符集，避免响应头注入
_DEPT_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
# 来源系统编码格式与契约 §2.4 保持一致
_SOURCE_SYSTEM_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
TIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"
DATE_FORMAT = "%Y-%m-%d"

CLEANING_ACTION_LABELS = {
    "trim": "去除首尾空白",
    "nullify": "空值转 NULL",
    "lower": "转为小写",
}

FACE_STATUS_LABELS = {1: "有效", 2: "已撤回", 3: "已失效"}
PURPOSE_LABELS = {"ACCESS": "门禁通行", "ATTEND": "考勤", "TRACE": "安全追溯"}

GrantChecker = Callable[[AsyncSession, str, frozenset[str]], Awaitable[int | None]]
# 导出授权返回 `(grant_id, max_rows)`；max_rows 为该授权单允许的条数上限。
ExportGrantChecker = Callable[
    [AsyncSession, str, frozenset[str]], Awaitable[tuple[int, int | None] | None]
]

# 关键词命中：person_id / 学号 / 工号 / 姓名模糊 / 别名（卡号等）精确匹配。
# `ESCAPE '!'` 防止用户输入的 % 和 _ 被当成通配符。
_MATCH = (
    "person_id = :kw OR student_no = :kw OR staff_no = :kw "
    "OR name LIKE :pattern ESCAPE '!' "
    "OR person_id IN (SELECT a.person_id FROM person_alias a WHERE a.source_pk = :kw)"
)
_COLUMNS = (
    "person_id, student_no, staff_no, name, dept_id, dept_name, "
    "person_type, status, source_system, updated_at"
)
# 仅拼接常量片段，所有值均通过绑定参数传入（S608 按「字符串拼接即注入」误报）
_SEARCH_SQL = text(
    "SELECT " + _COLUMNS + " FROM persons WHERE (" + _MATCH + ") "  # noqa: S608
    "ORDER BY person_id LIMIT :limit OFFSET :offset"
)
_SEARCH_SCOPED_SQL = text(
    "SELECT " + _COLUMNS + " FROM persons WHERE (" + _MATCH + ") "  # noqa: S608
    "AND dept_id IN :depts ORDER BY person_id LIMIT :limit OFFSET :offset"
).bindparams(bindparam("depts", expanding=True))
_SEARCH_COUNT_SQL = text(
    "SELECT COUNT(*) FROM persons WHERE (" + _MATCH + ")"  # noqa: S608
)
_SEARCH_COUNT_SCOPED_SQL = text(
    "SELECT COUNT(*) FROM persons WHERE (" + _MATCH + ") "  # noqa: S608
    "AND dept_id IN :depts"
).bindparams(bindparam("depts", expanding=True))
_DISTINCT_DEPT_SQL = text(
    "SELECT DISTINCT dept_id FROM persons WHERE (" + _MATCH + ")"  # noqa: S608
)
_DETAIL_SQL = text(
    "SELECT " + _COLUMNS + " FROM persons WHERE person_id = :person_id"  # noqa: S608
)
# 导出按单一部门取数，多取 1 行用于判断是否越过条数上限
_EXPORT_SQL = text(
    "SELECT " + _COLUMNS + " FROM persons WHERE dept_id = :dept_id "  # noqa: S608
    "ORDER BY person_id LIMIT :limit"
)
_EXPORT_KEYWORD_SQL = text(
    "SELECT " + _COLUMNS + " FROM persons WHERE dept_id = :dept_id "  # noqa: S608
    "AND (" + _MATCH + ") ORDER BY person_id LIMIT :limit"
)
# 导入 upsert：以 person_id 为主键覆盖可变字段，created_at 保留首次入库值
_UPSERT_PERSON_SQL = text(
    "INSERT INTO persons (person_id, student_no, staff_no, cert_hash, name, dept_id, "
    "dept_name, person_type, status, source_system, created_at, updated_at) VALUES "
    "(:person_id, :student_no, :staff_no, :cert_hash, :name, :dept_id, :dept_name, "
    ":person_type, :status, :source_system, :created_at, :updated_at) AS new "
    "ON DUPLICATE KEY UPDATE student_no=new.student_no, staff_no=new.staff_no, "
    "cert_hash=new.cert_hash, name=new.name, dept_id=new.dept_id, dept_name=new.dept_name, "
    "person_type=new.person_type, status=new.status, source_system=new.source_system, "
    "updated_at=new.updated_at"
)
# 数据质量巡检：全列取出后在 service 层逐行判定，SQL 只负责范围裁剪
_VALIDATION_SQL = text(
    "SELECT person_id, student_no, staff_no, cert_hash, name, dept_id, dept_name, "
    "person_type, status, source_system, created_at, updated_at "
    "FROM persons ORDER BY person_id LIMIT :limit"
)
_VALIDATION_SCOPED_SQL = text(
    "SELECT person_id, student_no, staff_no, cert_hash, name, dept_id, dept_name, "
    "person_type, status, source_system, created_at, updated_at "
    "FROM persons WHERE dept_id IN :depts ORDER BY person_id LIMIT :limit"
).bindparams(bindparam("depts", expanding=True))
# 数据清洗：读取全列后在 service 层判定；只更新可确定性修复的列
_CLEANING_SQL = text(
    "SELECT person_id, student_no, staff_no, cert_hash, name, dept_id, dept_name, "
    "person_type, status, source_system, created_at, updated_at "
    "FROM persons ORDER BY person_id LIMIT :limit"
)
_CLEANING_DEPT_SQL = text(
    "SELECT person_id, student_no, staff_no, cert_hash, name, dept_id, dept_name, "
    "person_type, status, source_system, created_at, updated_at "
    "FROM persons WHERE dept_id = :dept_id ORDER BY person_id LIMIT :limit"
)
# 全量对账：只取该来源系统的条数，不读取任何人员字段
_RECONCILE_COUNT_SQL = text("SELECT COUNT(*) FROM persons WHERE source_system = :source_system")
# 批量更新必须走参数化 executemany；updated_at 保留源系统口径，清洗不改写
_UPDATE_CLEANED_SQL = text(
    "UPDATE persons SET student_no = :student_no, staff_no = :staff_no, "
    "cert_hash = :cert_hash, name = :name, dept_id = :dept_id, "
    "dept_name = :dept_name, source_system = :source_system "
    "WHERE person_id = :person_id"
)


class ImportAuditWriter(Protocol):
    """路由层的 `AuditRecorder` 结构兼容即可，避免 service 依赖 FastAPI 依赖注入。"""

    async def record(
        self,
        *,
        result_cnt: int | None = None,
        target_id: str | None = None,
        query_cond: str | None = None,
        grant_id: int | None = None,
        outcome: str | None = None,
    ) -> None: ...


# 人脸引用：只取状态与时间，`feature_ref` 属敏感引用，任何接口都不返回明文
_FACE_SQL = text(
    "SELECT person_id, feature_version, captured_at, source_system, status, updated_at "
    "FROM face_ref WHERE person_id = :person_id"
)
# 同意凭证：只追加表，按签署时间倒序；撤回以新增行表达
_CONSENT_SQL = text(
    "SELECT consent_id, purpose_code, consent_at, withdraw_at, evidence_ref "
    "FROM consent WHERE person_id = :person_id "
    "ORDER BY consent_at DESC, consent_id DESC LIMIT :limit OFFSET :offset"
)
_CONSENT_COUNT_SQL = text("SELECT COUNT(*) FROM consent WHERE person_id = :person_id")


@dataclass(frozen=True, slots=True)
class PersonBrief:
    person_id: str
    name: str
    dept_id: str


@dataclass(frozen=True, slots=True)
class PersonView:
    person_id: str
    student_no: str | None
    staff_no: str | None
    name: str
    dept_id: str
    dept_name: str | None
    person_type: int
    status: int
    source_system: str
    updated_at: datetime

    def to_dict(self, *, mask_name: bool = True) -> dict[str, object]:
        return {
            "person_id": self.person_id,
            "student_no": self.student_no,
            "staff_no": self.staff_no,
            "name": masked_name(self.name) if mask_name else self.name,
            "dept_id": self.dept_id,
            "dept_name": self.dept_name,
            "person_type": self.person_type,
            "status": self.status,
            "source_system": self.source_system,
            "updated_at": self.updated_at.strftime(TIME_FORMAT)[:-3],
        }


@dataclass(frozen=True, slots=True)
class PersonPage:
    total: int
    page: int
    size: int
    items: list[PersonView]
    grant_id: int | None = None

    def to_dict(self, *, mask_name: Callable[[PersonView], bool]) -> dict[str, object]:
        data: dict[str, object] = {
            "total": self.total,
            "page": self.page,
            "size": self.size,
            "items": [item.to_dict(mask_name=mask_name(item)) for item in self.items],
        }
        if self.grant_id is not None:
            data["grant_id"] = self.grant_id
        return data


@dataclass(frozen=True, slots=True)
class PersonDetail:
    person: PersonView
    grant_id: int | None = None


@dataclass(frozen=True, slots=True)
class PersonExport:
    dept_id: str
    items: list[PersonView]
    grant_id: int


@dataclass(frozen=True, slots=True)
class ImportResult:
    total: int
    written: int

    def to_dict(self) -> dict[str, object]:
        return {"dataset": "persons", "total": self.total, "written": self.written}


@dataclass(frozen=True, slots=True)
class ValidationIssueView:
    person_id: str
    field: str
    reason: str
    severity: str

    def to_dict(self) -> dict[str, object]:
        return {
            "person_id": self.person_id,
            "field": self.field,
            "reason": self.reason,
            "severity": self.severity,
        }


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """数据质量巡检结果：只含计数与问题清单，不含证件哈希、姓名等敏感值。"""

    scanned: int
    invalid_persons: int
    issue_count: int
    page: int
    size: int
    issues: list[ValidationIssueView]

    def to_dict(self) -> dict[str, object]:
        return {
            "dataset": "persons",
            "scanned": self.scanned,
            "invalid_persons": self.invalid_persons,
            "issue_count": self.issue_count,
            "page": self.page,
            "size": self.size,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True, slots=True)
class CleaningChangeView:
    person_id: str
    field: str
    action: str

    def to_dict(self) -> dict[str, object]:
        return {
            "person_id": self.person_id,
            "field": self.field,
            "action": self.action,
            "action_label": CLEANING_ACTION_LABELS.get(self.action, self.action),
        }


@dataclass(frozen=True, slots=True)
class CleaningIssueView:
    person_id: str
    field: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {"person_id": self.person_id, "field": self.field, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class CleaningReport:
    """清洗报告：只含人员标识、列名与计数，不含任何字段原值。"""

    scanned: int
    applied: bool
    cleanable_persons: int
    cleanable_fields: int
    updated_persons: int
    skipped_persons: int
    issue_count: int
    issues: list[CleaningIssueView]
    issues_truncated: bool
    changes: list[CleaningChangeView]
    changes_truncated: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "dataset": "persons",
            "applied": self.applied,
            "scanned": self.scanned,
            "cleanable_persons": self.cleanable_persons,
            "cleanable_fields": self.cleanable_fields,
            "updated_persons": self.updated_persons,
            "skipped_persons": self.skipped_persons,
            "issue_count": self.issue_count,
            "issues_truncated": self.issues_truncated,
            "issues": [issue.to_dict() for issue in self.issues],
            "changes_truncated": self.changes_truncated,
            "changes": [change.to_dict() for change in self.changes],
        }


@dataclass(frozen=True, slots=True)
class TransformIssueView:
    line: int
    field: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {"line": self.line, "field": self.field, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class TransformReport:
    """转换预览：只含行号、列名与计数，不回显姓名、证件哈希等字段值。"""

    total_rows: int
    transformed: int
    skipped: int
    issue_count: int
    issues_truncated: bool
    issues: list[TransformIssueView]

    def to_dict(self) -> dict[str, object]:
        return {
            "dataset": "persons",
            "total_rows": self.total_rows,
            "transformed": self.transformed,
            "skipped": self.skipped,
            "issue_count": self.issue_count,
            "issues_truncated": self.issues_truncated,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    """全量对账报告：只含条数与差异率，不回显任何人员字段。"""

    source_system: str
    result: ReconcileResult

    def to_dict(self) -> dict[str, object]:
        return {
            "dataset": "persons",
            "source_system": self.source_system,
            **self.result.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class FaceStatusView:
    """人脸特征引用状态：不含 `feature_ref` 明文，也不含任何特征本体。"""

    person_id: str
    feature_version: int | None
    captured_at: date | None
    source_system: str | None
    status: int | None
    updated_at: datetime | None

    def to_dict(self) -> dict[str, object]:
        return {
            "person_id": self.person_id,
            "has_record": self.status is not None,
            "status": self.status,
            "status_label": (
                FACE_STATUS_LABELS.get(self.status, "未知") if self.status is not None else "无记录"
            ),
            "feature_version": self.feature_version,
            "captured_at": self.captured_at.strftime(DATE_FORMAT)
            if self.captured_at is not None
            else None,
            "source_system": self.source_system,
            "updated_at": self.updated_at.strftime(TIME_FORMAT)[:-3]
            if self.updated_at is not None
            else None,
        }


@dataclass(frozen=True, slots=True)
class ConsentView:
    consent_id: int
    purpose_code: str
    consent_at: datetime
    withdraw_at: datetime | None
    evidence_ref: str

    def to_dict(self) -> dict[str, object]:
        return {
            "consent_id": self.consent_id,
            "purpose_code": self.purpose_code,
            "purpose_label": PURPOSE_LABELS.get(self.purpose_code, "其他用途"),
            "consent_at": self.consent_at.strftime(TIME_FORMAT)[:-3],
            "withdraw_at": self.withdraw_at.strftime(TIME_FORMAT)[:-3]
            if self.withdraw_at is not None
            else None,
            "active": self.withdraw_at is None,
            "evidence_ref": self.evidence_ref,
        }


@dataclass(frozen=True, slots=True)
class ConsentPage:
    total: int
    page: int
    size: int
    items: list[ConsentView]
    grant_id: int | None = None

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "total": self.total,
            "page": self.page,
            "size": self.size,
            "items": [item.to_dict() for item in self.items],
        }
        if self.grant_id is not None:
            data["grant_id"] = self.grant_id
        return data


async def get_person_brief(session: AsyncSession, person_id: str) -> PersonBrief | None:
    """只取查询展示与数据范围判定所需的最小字段。"""
    stmt = text("SELECT person_id, name, dept_id FROM persons WHERE person_id = :person_id")
    row = (await session.execute(stmt, {"person_id": person_id})).first()
    if row is None:
        return None
    return PersonBrief(person_id=row[0], name=row[1], dept_id=row[2])


def _escape_like(value: str) -> str:
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


async def search_person_briefs(
    session: AsyncSession, keyword: str, limit: int
) -> list[PersonBrief]:
    """按人员ID/学号/工号/姓名/单位名模糊匹配解析人员，供跨模块只读检索。"""
    value = keyword.strip()
    if not value:
        return []
    stmt = text(
        "SELECT person_id, name, dept_id FROM persons "
        "WHERE person_id LIKE :pattern ESCAPE '!' "
        "OR student_no LIKE :pattern ESCAPE '!' "
        "OR staff_no LIKE :pattern ESCAPE '!' "
        "OR name LIKE :pattern ESCAPE '!' "
        "OR dept_name LIKE :pattern ESCAPE '!' "
        "ORDER BY person_id LIMIT :limit"
    )
    rows = (
        await session.execute(stmt, {"pattern": f"%{_escape_like(value)}%", "limit": limit})
    ).all()
    return [PersonBrief(person_id=row[0], name=row[1], dept_id=row[2]) for row in rows]


def _validate_keyword(keyword: str) -> str:
    value = keyword.strip()
    if len(value) < MIN_KEYWORD_LEN:
        raise InvalidParamError(f"关键词至少 {MIN_KEYWORD_LEN} 个字符")
    if len(value) > MAX_KEYWORD_LEN:
        raise InvalidParamError(f"关键词不得超过 {MAX_KEYWORD_LEN} 个字符")
    return value


def _validate_paging(page: int, size: int) -> None:
    if page < 1:
        raise InvalidParamError("页码必须大于等于 1")
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise InvalidParamError(f"每页条数必须在 1 到 {MAX_PAGE_SIZE} 之间")


def name_masker(principal: Principal) -> Callable[[PersonView], bool]:
    """姓名可见性判定：列表、CSV 导出与详情共用，阈值只在 service 层。"""
    return lambda view: mask_name_for(principal, view.dept_id)


def _view(row: Row[Any]) -> PersonView:
    return PersonView(
        person_id=row[0],
        student_no=row[1],
        staff_no=row[2],
        name=row[3],
        dept_id=row[4],
        dept_name=row[5],
        person_type=row[6],
        status=row[7],
        source_system=row[8],
        updated_at=row[9],
    )


async def _scoped_depts(
    session: AsyncSession,
    *,
    principal: Principal,
    params: dict[str, object],
    grant_checker: GrantChecker,
) -> tuple[frozenset[str] | None, int | None]:
    """解析本次检索允许的部门集合。

    返回 `(None, None)` 表示全局可见；返回 `(部门集合, grant_id)` 表示需按集合过滤。
    范围外部门必须由一张覆盖全部范围的授权单兜底，否则直接拒绝。
    """
    if principal.role in GLOBAL_ROLES:
        return None, None

    rows = (await session.execute(_DISTINCT_DEPT_SQL, params)).all()
    matched = frozenset(str(row[0]) for row in rows if row[0] is not None)
    if not matched:
        return frozenset(), None

    allowed = frozenset(principal.dept_ids)
    outside = matched - allowed
    if not outside:
        return matched, None

    grant_id = await grant_checker(session, principal.user_id, outside)
    if grant_id is None:
        raise ScopeNotAllowedError()
    return matched, grant_id


async def search_persons(
    session: AsyncSession,
    *,
    keyword: str,
    principal: Principal,
    grant_checker: GrantChecker,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> PersonPage:
    """按关键词检索人员，结果按数据范围裁剪；跨部门必须有授权单。"""
    await require_capability(
        session, principal=principal, resource="person", action="read", message="无权查询人员信息"
    )
    value = _validate_keyword(keyword)
    _validate_paging(page, size)

    params: dict[str, object] = {"kw": value, "pattern": f"%{_escape_like(value)}%"}
    depts, grant_id = await _scoped_depts(
        session, principal=principal, params=params, grant_checker=grant_checker
    )
    if depts is not None and not depts:
        return PersonPage(total=0, page=page, size=size, items=[], grant_id=grant_id)

    paging: dict[str, object] = {"limit": size, "offset": (page - 1) * size}
    if depts is None:
        total = int((await session.scalar(_SEARCH_COUNT_SQL, params)) or 0)
        rows = (await session.execute(_SEARCH_SQL, {**params, **paging})).all()
    else:
        scoped_params: dict[str, object] = {**params, "depts": sorted(depts)}
        total = int((await session.scalar(_SEARCH_COUNT_SCOPED_SQL, scoped_params)) or 0)
        rows = (await session.execute(_SEARCH_SCOPED_SQL, {**scoped_params, **paging})).all()

    return PersonPage(
        total=total,
        page=page,
        size=size,
        items=[_view(row) for row in rows],
        grant_id=grant_id,
    )


async def get_person_detail(
    session: AsyncSession,
    *,
    person_id: str,
    principal: Principal,
    grant_checker: GrantChecker,
) -> PersonDetail:
    """人员详情；不返回证件哈希、人脸特征值与任何行踪数据。"""
    await require_capability(
        session, principal=principal, resource="person", action="read", message="无权查询人员信息"
    )
    row = (await session.execute(_DETAIL_SQL, {"person_id": person_id})).first()
    if row is None:
        raise NotFoundError("人员不存在")

    view = _view(row)
    if principal.role in GLOBAL_ROLES or view.dept_id in principal.dept_ids:
        return PersonDetail(person=view)

    grant_id = await grant_checker(session, principal.user_id, frozenset({view.dept_id}))
    if grant_id is None:
        raise ScopeNotAllowedError()
    return PersonDetail(person=view, grant_id=grant_id)


async def _authorize_person(
    session: AsyncSession,
    *,
    person_id: str,
    principal: Principal,
    grant_checker: GrantChecker,
) -> int | None:
    """先确认人员存在并完成数据范围判定，再读取合规数据。

    合规数据（人脸引用、同意凭证）必须先过范围检查，避免越权探测人员是否存在。
    """
    row = (await session.execute(_DETAIL_SQL, {"person_id": person_id})).first()
    if row is None:
        raise NotFoundError("人员不存在")
    view = _view(row)

    if principal.role in GLOBAL_ROLES or view.dept_id in principal.dept_ids:
        return None

    grant_id = await grant_checker(session, principal.user_id, frozenset({view.dept_id}))
    if grant_id is None:
        raise ScopeNotAllowedError()
    return grant_id


async def get_face_status(
    session: AsyncSession,
    *,
    person_id: str,
    principal: Principal,
    grant_checker: GrantChecker,
) -> tuple[FaceStatusView, int | None]:
    """人脸引用状态（中心侧）；无记录时 status 为 None，前端展示「无记录」。

    只返回引用状态与时间，`feature_ref` 明文与特征本体一律不出库。
    契约定位为人员页状态列，按人员查询权限开放，不额外收紧到合规角色。
    """
    await require_capability(
        session, principal=principal, resource="person", action="read", message="无权查询人员信息"
    )
    grant_id = await _authorize_person(
        session, person_id=person_id, principal=principal, grant_checker=grant_checker
    )
    row = (await session.execute(_FACE_SQL, {"person_id": person_id})).first()
    if row is None:
        return FaceStatusView(person_id, None, None, None, None, None), grant_id
    return (
        FaceStatusView(
            person_id=row[0],
            feature_version=row[1],
            captured_at=row[2],
            source_system=row[3],
            status=row[4],
            updated_at=row[5],
        ),
        grant_id,
    )


async def list_consents(
    session: AsyncSession,
    *,
    person_id: str,
    principal: Principal,
    grant_checker: GrantChecker,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> ConsentPage:
    """同意凭证列表；只追加表，撤回以新增行表达，历史永久保留。"""
    await require_capability(
        session,
        principal=principal,
        resource="person",
        action="consent",
        message="无权查询合规数据",
    )
    _validate_paging(page, size)
    grant_id = await _authorize_person(
        session, person_id=person_id, principal=principal, grant_checker=grant_checker
    )
    params: dict[str, object] = {"person_id": person_id}
    total = int((await session.scalar(_CONSENT_COUNT_SQL, params)) or 0)
    rows = (
        await session.execute(
            _CONSENT_SQL,
            {**params, "limit": size, "offset": (page - 1) * size},
        )
    ).all()
    items = [
        ConsentView(
            consent_id=row[0],
            purpose_code=row[1],
            consent_at=row[2],
            withdraw_at=row[3],
            evidence_ref=row[4],
        )
        for row in rows
    ]
    return ConsentPage(total=total, page=page, size=size, items=items, grant_id=grant_id)


async def export_persons(
    session: AsyncSession,
    *,
    dept_id: str,
    keyword: str | None,
    principal: Principal,
    export_grant_checker: ExportGrantChecker,
) -> PersonExport:
    """按部门批量导出人员（单部门、单次 ≤ MAX_EXPORT_ROWS）。

    批量导出一律要求覆盖该部门的导出授权单（grant_type=2），全局角色也不例外：
    这是红线 8 的强制约束，不做「本部门免授权」的放行。授权单若声明了 `max_rows`，
    实际导出条数不得超过该额度。姓名脱敏口径由路由层按角色决定。
    """
    await require_capability(
        session, principal=principal, resource="person", action="export", message="无权导出人员数据"
    )
    dept = dept_id.strip()
    if not _DEPT_PATTERN.match(dept):
        raise InvalidParamError("部门编码不合法")
    params: dict[str, object] = {"dept_id": dept}
    sql = _EXPORT_SQL
    if keyword is not None:
        value = _validate_keyword(keyword)
        params.update({"kw": value, "pattern": f"%{_escape_like(value)}%"})
        sql = _EXPORT_KEYWORD_SQL

    allowance = await export_grant_checker(session, principal.user_id, frozenset({dept}))
    if allowance is None:
        raise GrantRequiredError("批量导出需持有覆盖该部门的导出授权单")
    grant_id, quota = allowance

    limit = MAX_EXPORT_ROWS
    if quota is not None:
        limit = min(limit, quota)
    rows = (await session.execute(sql, {**params, "limit": limit + 1})).all()
    if len(rows) > limit:
        raise ResultTooLargeError(f"导出条数超过上限 {limit}，请缩小范围或申请更高额度")
    return PersonExport(dept_id=dept, items=[_view(row) for row in rows], grant_id=grant_id)


async def validate_persons(
    session: AsyncSession,
    *,
    principal: Principal,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> ValidationReport:
    """人员主数据质量巡检（只读）：按数据范围扫描，返回问题清单与计数。

    单次最多扫描 `MAX_VALIDATION_ROWS` 行，超出即拒绝并提示缩小范围；
    问题清单在 service 层分页，避免一次返回过多行。
    """
    await require_capability(
        session, principal=principal, resource="person", action="read", message="无权查询人员信息"
    )
    _validate_paging(page, size)

    params: dict[str, object] = {}
    depts: frozenset[str] | None = None
    if principal.role not in GLOBAL_ROLES:
        # 非全局角色只能巡检本部门，不做跨部门授权放行：巡检是管理动作，不因授权单扩大
        depts = frozenset(principal.dept_ids)
        if not depts:
            return ValidationReport(0, 0, 0, page, size, [])

    sql = _VALIDATION_SQL
    if depts is not None:
        sql = _VALIDATION_SCOPED_SQL
        params["depts"] = sorted(depts)
    rows = (await session.execute(sql, {**params, "limit": MAX_VALIDATION_ROWS + 1})).all()
    if len(rows) > MAX_VALIDATION_ROWS:
        raise ResultTooLargeError(f"待巡检数据超过 {MAX_VALIDATION_ROWS} 行，请按部门分批巡检")

    records = [
        PersonRecord(
            person_id=row[0],
            student_no=row[1],
            staff_no=row[2],
            cert_hash=row[3],
            name=row[4],
            dept_id=row[5],
            dept_name=row[6],
            person_type=row[7],
            status=row[8],
            source_system=row[9],
            created_at=row[10],
            updated_at=row[11],
        )
        for row in rows
    ]
    issues = validate_rows(records)
    invalid_persons = len({issue.person_id for issue in issues})
    offset = (page - 1) * size
    page_issues = [
        ValidationIssueView(
            person_id=issue.person_id,
            field=issue.field,
            reason=issue.reason,
            severity=issue.severity,
        )
        for issue in issues[offset : offset + size]
    ]
    return ValidationReport(
        scanned=len(records),
        invalid_persons=invalid_persons,
        issue_count=len(issues),
        page=page,
        size=size,
        issues=page_issues,
    )


def _clean_dept(dept_id: str | None) -> str | None:
    if dept_id is None:
        return None
    dept = dept_id.strip()
    if not _DEPT_PATTERN.match(dept):
        raise InvalidParamError("部门编码不合法")
    return dept


async def _load_cleaning_rows(session: AsyncSession, *, dept_id: str | None) -> list[PersonRecord]:
    params: dict[str, object] = {"limit": MAX_CLEANING_ROWS + 1}
    sql = _CLEANING_SQL
    if dept_id is not None:
        sql = _CLEANING_DEPT_SQL
        params["dept_id"] = dept_id
    rows = (await session.execute(sql, params)).all()
    if len(rows) > MAX_CLEANING_ROWS:
        raise ResultTooLargeError(f"待清洗数据超过 {MAX_CLEANING_ROWS} 行，请按部门分批清洗")
    return [
        PersonRecord(
            person_id=row[0],
            student_no=row[1],
            staff_no=row[2],
            cert_hash=row[3],
            name=row[4],
            dept_id=row[5],
            dept_name=row[6],
            person_type=row[7],
            status=row[8],
            source_system=row[9],
            created_at=row[10],
            updated_at=row[11],
        )
        for row in rows
    ]


def _cleaning_report(
    plan: CleaningPlan, *, scanned: int, applied: bool, updated: int
) -> CleaningReport:
    issues = plan.issues
    changes = plan.changes
    return CleaningReport(
        scanned=scanned,
        applied=applied,
        cleanable_persons=len(plan.cleaned),
        cleanable_fields=len(changes),
        updated_persons=updated,
        skipped_persons=len({issue.person_id for issue in issues}),
        issue_count=len(issues),
        issues=[
            CleaningIssueView(issue.person_id, issue.field, issue.reason)
            for issue in issues[:MAX_CLEANING_REPORT_ITEMS]
        ],
        issues_truncated=len(issues) > MAX_CLEANING_REPORT_ITEMS,
        changes=[
            CleaningChangeView(change.person_id, change.field, change.action)
            for change in changes[:MAX_CLEANING_REPORT_ITEMS]
        ],
        changes_truncated=len(changes) > MAX_CLEANING_REPORT_ITEMS,
    )


async def preview_person_cleaning(
    session: AsyncSession, *, principal: Principal, dept_id: str | None = None
) -> CleaningReport:
    """清洗预览：只读，返回可自动修复的变更与不可修复的问题计数。"""
    await require_capability(
        session, principal=principal, resource="person", action="import", message="无权清洗人员数据"
    )
    dept = _clean_dept(dept_id)
    rows = await _load_cleaning_rows(session, dept_id=dept)
    plan = plan_cleaning(rows)
    return _cleaning_report(plan, scanned=len(rows), applied=False, updated=0)


async def apply_person_cleaning(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: ImportAuditWriter,
    dept_id: str | None = None,
) -> CleaningReport:
    """执行清洗：整批事务、参数化 executemany，提交前记 ATTEMPT、提交后补 SUCCESS。

    有问题的行整行跳过，不阻断其余行；更新只覆盖可确定性修复的列。
    """
    try:
        await require_capability(
            session,
            principal=principal,
            resource="person",
            action="import",
            message="无权清洗人员数据",
        )
    except PermissionDeniedError:
        await audit.record(
            result_cnt=0,
            query_cond="dataset=persons;op=cleaning;reason=permission_denied",
            outcome="REJECTED",
        )
        raise
    dept = _clean_dept(dept_id)
    condition = "dataset=persons;op=cleaning" + (f";dept={dept}" if dept else "")
    try:
        rows = await _load_cleaning_rows(session, dept_id=dept)
    except AppError:
        await audit.record(result_cnt=0, query_cond=condition, outcome="REJECTED")
        raise

    plan = plan_cleaning(rows)
    if not plan.cleaned:
        await audit.record(result_cnt=0, query_cond=condition, outcome="SUCCESS")
        return _cleaning_report(plan, scanned=len(rows), applied=True, updated=0)

    params = [{"person_id": person.person_id, **person.values} for person in plan.cleaned]
    try:
        await session.execute(_UPDATE_CLEANED_SQL, params)
        await audit.record(result_cnt=len(params), query_cond=condition, outcome="ATTEMPT")
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        await audit.record(result_cnt=0, query_cond=condition, outcome="REJECTED")
        raise InvalidParamError("清洗后产生唯一键冲突，整批已回滚") from exc
    except Exception:
        await session.rollback()
        raise
    await audit.record(result_cnt=len(params), query_cond=condition, outcome="SUCCESS")
    return _cleaning_report(plan, scanned=len(rows), applied=True, updated=len(params))


async def transform_persons(
    session: AsyncSession,
    content: bytes,
    *,
    principal: Principal,
    source_system: str = "dc_person",
) -> TransformReport:
    """源系统人员数据转换预览：只读，返回契约化行数与问题清单，不落库。

    转换结果仅用于评估源数据能否进入 persons 契约，不返回任何字段原值；
    确认无误后由数据提供方按契约 CSV 走导入流程。
    """
    await require_capability(
        session, principal=principal, resource="person", action="import", message="无权转换人员数据"
    )
    source = source_system.strip()
    if not _SOURCE_SYSTEM_PATTERN.match(source):
        raise InvalidParamError("来源系统编码不合法")
    plan = transform_persons_csv(content, default_source_system=source)
    return TransformReport(
        total_rows=plan.total_rows,
        transformed=len(plan.rows),
        skipped=plan.total_rows - len(plan.rows),
        issue_count=len(plan.issues),
        issues_truncated=len(plan.issues) > MAX_TRANSFORM_REPORT_ITEMS,
        issues=[
            TransformIssueView(issue.line, issue.field, issue.reason)
            for issue in plan.issues[:MAX_TRANSFORM_REPORT_ITEMS]
        ],
    )


async def reconcile_persons(
    session: AsyncSession,
    content: bytes,
    *,
    principal: Principal,
    source_system: str = "dc_person",
) -> ReconcileReport:
    """人员全量对账：申报条数 ↔ 库内条数，只返回计数与差异率，不读取人员字段。"""
    await require_capability(
        session, principal=principal, resource="person", action="read", message="无权对账人员数据"
    )
    source = source_system.strip()
    if not _SOURCE_SYSTEM_PATTERN.match(source):
        raise InvalidParamError("来源系统编码不合法")
    declared_rows = count_person_rows(content)
    db_rows = await session.scalar(_RECONCILE_COUNT_SQL, {"source_system": source})
    return ReconcileReport(
        source_system=source,
        result=reconcile_counts(declared_rows, int(db_rows or 0)),
    )


def _import_params(row: PersonImportRow) -> dict[str, object]:
    return {
        "person_id": row.person_id,
        "student_no": row.student_no,
        "staff_no": row.staff_no,
        "cert_hash": row.cert_hash,
        "name": row.name,
        "dept_id": row.dept_id,
        "dept_name": row.dept_name,
        "person_type": row.person_type,
        "status": row.status,
        "source_system": row.source_system,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def import_persons(
    session: AsyncSession,
    *,
    content: bytes,
    principal: Principal,
    audit: ImportAuditWriter,
) -> ImportResult:
    """整批导入人员主数据：校验→单事务 upsert→审计闭环。

    任一行不合法即整批拒收；唯一标识冲突整批回滚；写入前记 ATTEMPT、提交后记 SUCCESS。
    """
    try:
        await require_capability(
            session,
            principal=principal,
            resource="person",
            action="import",
            message="无权导入人员数据",
        )
    except PermissionDeniedError:
        await audit.record(
            result_cnt=0,
            query_cond="dataset=persons;import;reason=permission_denied",
            outcome="REJECTED",
        )
        raise
    try:
        rows = parse_persons_csv(content)
    except ImportRejectedError as exc:
        problems = exc.data.get("problems", []) if isinstance(exc.data, dict) else []
        await audit.record(
            result_cnt=0,
            query_cond=f"dataset=persons;import=rejected;problems={len(problems)}",
            outcome="REJECTED",
        )
        raise

    params = [_import_params(row) for row in rows]
    try:
        await session.execute(_UPSERT_PERSON_SQL, params)
        await audit.record(
            result_cnt=len(params),
            query_cond="dataset=persons;import=upsert",
            outcome="ATTEMPT",
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        await audit.record(
            result_cnt=0,
            query_cond="dataset=persons;import=conflict",
            outcome="REJECTED",
        )
        raise InvalidParamError("学号/工号/证件哈希与既有人员冲突，整批已回滚") from exc
    except Exception:
        await session.rollback()
        raise
    await audit.record(
        result_cnt=len(params),
        query_cond="dataset=persons;import=upsert",
        outcome="SUCCESS",
    )
    return ImportResult(total=len(params), written=len(params))
