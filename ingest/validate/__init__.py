"""四类质量校验：结构、业务、一致性、引用完整性。

任一类别不通过即整批拒收（写入 ingest_batch.status=6 并记录 reject_reason）。
"""

from enum import StrEnum


class ValidationCategory(StrEnum):
    STRUCTURE = "structure"
    BUSINESS = "business"
    CONSISTENCY = "consistency"
    REFERENTIAL = "referential"
