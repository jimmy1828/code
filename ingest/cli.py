"""接入层命令行入口：uv run python -m ingest --source dc_dorm --dataset access_records --input x.csv

退出码：0 校验通过；2 整批拒收；1 运行错误。摘要只打印批次号、来源、计数与首个失败项，
禁止打印任何行内容。
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from ingest.config import DATASETS, SOURCE_CODES
from ingest.pipeline import IngestReport, ingest_file
from ingest.reference import DbReferenceData, ReferenceData


class _EmptyReferenceData:
    """离线试跑用：所有引用查询返回空集合（--no-db）。"""

    async def person_ids_exist(self, ids: Sequence[str]) -> set[str]:
        return set()

    async def gate_ids_exist(self, ids: Sequence[str]) -> set[str]:
        return set()

    async def resolve_aliases(self, source_system: str, keys: Sequence[str]) -> dict[str, str]:
        return {}

    async def alias_conflicts(
        self, source_system: str, keys: Sequence[str]
    ) -> dict[str, list[str]]:
        return {}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ingest", description="GAMS 接入层：CSV → 干净文件 + 报告"
    )
    parser.add_argument("--source", required=True, choices=SOURCE_CODES)
    parser.add_argument("--dataset", required=True, choices=DATASETS)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--batch-id", default=None)
    parser.add_argument("--staging-dir", default=None)
    parser.add_argument("--manifest", default=None, type=Path)
    parser.add_argument("--no-db", action="store_true", help="离线试跑，不查询数据库")
    return parser


def _summary(report: IngestReport) -> str:
    lines = [
        f"batch_id={report.batch_id}",
        f"source_system={report.source_system} dataset={report.dataset}",
        f"declared={report.declared_count} received={report.received_count} "
        f"accepted={report.accepted_count} rejected={report.rejected_count} "
        f"duplicated={report.duplicated_count}",
        f"valid={report.valid}",
        f"first_reason={report.first_reason or '-'}",
        f"report={report.report_path}",
    ]
    return "\n".join(lines)


async def _run(args: argparse.Namespace) -> IngestReport:
    reference: ReferenceData = _EmptyReferenceData() if args.no_db else DbReferenceData()
    return await ingest_file(
        source_system=args.source,
        dataset=args.dataset,
        input_path=args.input,
        batch_id=args.batch_id,
        staging_dir=args.staging_dir,
        reference=reference,
        manifest_path=args.manifest,
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        report = asyncio.run(_run(args))
    except Exception as exc:  # 运行错误统一转退出码 1；异常信息只含类型与消息，不含行内容
        print(f"运行错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(_summary(report))
    return 0 if report.valid else 2
