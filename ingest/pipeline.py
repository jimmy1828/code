"""接入编排：原始文件落 staging → 映射 → 去重 → 四类校验 → 干净文件与报告。

本模块只做编排，不含业务规则；不写任何数据库表——写 ingest_batch / ingest_queue
由 app/modules/ops 服务负责（接入层禁止 import app.modules）。
"""

import csv
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.shared.time import now_local
from ingest.adapters import get_adapter
from ingest.adapters.base import Adapter, ContractRow
from ingest.clean import dedupe_identical, strip_values
from ingest.config import DATASETS, MAX_FILE_BYTES, SOURCE_CODES
from ingest.config import staging_dir as default_staging_dir
from ingest.reconcile import ReconcileResult, reconcile
from ingest.reference import ReferenceData
from ingest.staging.store import stage_raw, write_clean_csv, write_report
from ingest.validate import ValidationCategory
from ingest.validate.pipeline import ValidationResult, run_validations
from ingest.validate.rules import RuleViolation

BATCH_ID_FORMAT = "%Y%m%d%H%M%S"
# 映射阶段最多保留的 violation 数，避免内存膨胀
MAX_MAPPING_VIOLATIONS = 20


@dataclass(frozen=True, slots=True)
class IngestReport:
    batch_id: str
    source_system: str
    dataset: str
    declared_count: int
    received_count: int
    accepted_count: int
    rejected_count: int
    duplicated_count: int
    valid: bool
    first_reason: str | None
    staging_path: str
    clean_path: str | None
    report_path: str
    reconcile: ReconcileResult
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["reconcile"] = asdict(self.reconcile)
        return data


def _generate_batch_id(source_system: str) -> str:
    return f"{source_system}-{now_local().strftime(BATCH_ID_FORMAT)}-0001"


def _read_manifest(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """读取 CSV：优先 UTF-8（含 BOM），否则回退 GB18030（Excel 另存默认编码）。"""
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                reader = csv.DictReader(handle)
                header = list(reader.fieldnames or [])
                rows = [
                    strip_values(
                        {key: value or "" for key, value in row.items() if key is not None}
                    )
                    for row in reader
                ]
            return header, rows
        except UnicodeDecodeError:
            continue
    raise ValueError("CSV 编码无法识别，请使用 UTF-8 或 GB18030")


def _first_reason(violations: Sequence[RuleViolation]) -> str | None:
    if not violations:
        return None
    first = violations[0]
    field = first.field or "-"
    return f"{first.category}:{field}:{first.reason}"


def _map_rows(
    source_rows: Sequence[Mapping[str, str]], adapter: Adapter, batch_id: str
) -> tuple[list[ContractRow], list[RuleViolation]]:
    mapped: list[ContractRow] = []
    violations: list[RuleViolation] = []
    for index, source_row in enumerate(source_rows, start=1):
        row, row_violations = adapter.to_contract_row(source_row, batch_id=batch_id)
        for violation in row_violations:
            if len(violations) < MAX_MAPPING_VIOLATIONS:
                violations.append(
                    RuleViolation(violation.category, index, violation.field, violation.reason)
                )
        mapped.append(row)
    return mapped, violations


def _validate_source_rows(
    source_rows: Sequence[Mapping[str, str]], adapter: Adapter
) -> list[RuleViolation]:
    """在映射前先检查源列是否齐全，缺列时直接按结构错误整批拒收。"""
    if not source_rows:
        return []
    present = set(source_rows[0].keys())
    return [
        RuleViolation(ValidationCategory.STRUCTURE, None, column, "源文件缺少必需列")
        for column in adapter.required_columns
        if column not in present
    ]


def _collect_alias_keys(source_rows: Sequence[Mapping[str, str]], adapter: Adapter) -> list[str]:
    """收集本批所有可翻译的人员标识，按 source_pk 去重并保持首次出现顺序。

    person_alias 的唯一键为 (source_system, alias_type, source_pk)，同一源系统内
    source_pk 唯一，故按 source_pk 查询即可覆盖全部 alias_type。
    """
    keys: dict[str, None] = {}
    for source_row in source_rows:
        for alias_key in adapter.lookup_aliases(source_row):
            keys.setdefault(alias_key.source_pk, None)
    return list(keys)


def _translate_person_ids(rows: list[ContractRow], mapping: Mapping[str, str]) -> list[ContractRow]:
    """把源人员标识替换为 person_id；未命中别名时保留原值，交给引用完整性校验。"""
    for row in rows:
        person_id = row.get("person_id")
        if person_id and person_id in mapping:
            row["person_id"] = mapping[person_id]
    return rows


async def ingest_file(
    *,
    source_system: str,
    dataset: str,
    input_path: Path,
    batch_id: str | None = None,
    staging_dir: str | None = None,
    reference: ReferenceData | None = None,
    manifest_path: Path | None = None,
) -> IngestReport:
    """接入一个文件并返回报告。

    一期仅支持 CSV；xlsx 由提供方另存为 CSV 后投递（不引入 openpyxl 依赖）。
    """
    if source_system not in SOURCE_CODES:
        raise ValueError(f"未知来源系统：{source_system}")
    if dataset not in DATASETS:
        raise ValueError(f"未知数据集：{dataset}")
    if not input_path.is_file():
        raise FileNotFoundError(f"输入文件不存在：{input_path}")
    if input_path.suffix.lower() != ".csv":
        raise ValueError("一期仅支持 CSV；xlsx 请由提供方另存为 CSV 后投递")
    if input_path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"文件超过单批上限 {MAX_FILE_BYTES} 字节")
    if reference is None:
        raise ValueError("必须注入 reference（DbReferenceData 或测试用 FakeReferenceData）")

    manifest = _read_manifest(manifest_path)
    if batch_id is None:
        batch_id = str(manifest.get("batch_id") or _generate_batch_id(source_system))
    declared_count = int(manifest.get("declared_count") or 0) if manifest else 0
    root = staging_dir or default_staging_dir()

    adapter = get_adapter(source_system)
    staged = stage_raw(
        input_path,
        source_system=source_system,
        dataset=dataset,
        batch_id=batch_id,
        staging_dir=root,
    )
    batch_dir = staged.parent.parent
    report_path = batch_dir / "report.json"
    clean_path = batch_dir / "clean.csv"

    warnings: list[str] = []
    header, source_rows = _read_csv_rows(input_path)
    received_count = len(source_rows)

    mapping_violations = _validate_source_rows(source_rows, adapter)
    if not mapping_violations:
        mapped_rows, mapping_violations = _map_rows(source_rows, adapter, batch_id)
    else:
        mapped_rows = []

    # 别名翻译：只读查询 person_alias；(source_system, source_pk) 命中多个 person_id 视为冲突
    if not mapping_violations:
        alias_keys = _collect_alias_keys(source_rows, adapter)
        conflicts = await reference.alias_conflicts(source_system, alias_keys)
        conflict_keys = {key for key, persons in conflicts.items() if len(persons) > 1}
        if conflict_keys:
            mapping_violations = [
                RuleViolation(
                    ValidationCategory.CONSISTENCY,
                    None,
                    "person_id",
                    f"person_alias 冲突 {len(conflict_keys)} 个人员标识，转人工核对",
                )
            ]
        else:
            alias_mapping = await reference.resolve_aliases(source_system, alias_keys)
            mapped_rows = _translate_person_ids(mapped_rows, alias_mapping)

    unique_rows, duplicated_count = dedupe_identical(mapped_rows)

    if mapping_violations:
        result = ValidationResult(
            ok=False, category=mapping_violations[0].category, violations=tuple(mapping_violations)
        )
    else:
        result = await run_validations(
            unique_rows,
            adapter=adapter,
            declared_count=declared_count,
            reference=reference,
        )

    accepted_count = len(unique_rows) if result.ok else 0
    rejected_count = 0 if result.ok else received_count
    reconcile_result = reconcile(
        declared_count, received_count, accepted_count, rejected_count, duplicated_count
    )
    if reconcile_result.alert:
        warnings.append(f"对账差异率 {reconcile_result.diff_ratio:.4%} 超过 0.5% 阈值")
    if duplicated_count:
        warnings.append(f"完全重复行 {duplicated_count} 条已去重")

    written_clean: Path | None = None
    if result.ok:
        written_clean = write_clean_csv(unique_rows, path=clean_path)

    report = IngestReport(
        batch_id=batch_id,
        source_system=source_system,
        dataset=dataset,
        declared_count=declared_count,
        received_count=received_count,
        accepted_count=accepted_count,
        rejected_count=rejected_count,
        duplicated_count=duplicated_count,
        valid=result.ok,
        first_reason=_first_reason(result.violations),
        staging_path=str(staged),
        clean_path=str(written_clean) if written_clean else None,
        report_path=str(report_path),
        reconcile=reconcile_result,
        warnings=warnings,
    )

    report_payload = report.to_dict()
    report_payload["header"] = header
    report_payload["violations"] = [asdict(violation) for violation in result.violations]
    report_payload["generated_at"] = now_local().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    write_report(report_payload, report_path)
    return report
