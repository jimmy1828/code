"""源系统适配器注册表。"""

from ingest.adapters.base import CONTRACT_FIELDS, Adapter, ContractRow
from ingest.adapters.dorm import DormAdapter
from ingest.adapters.library import LibraryAdapter
from ingest.adapters.security import SecurityAdapter

_ADAPTERS: dict[str, Adapter] = {
    "dc_dorm": DormAdapter(),
    "dc_security": SecurityAdapter(),
    "dc_library": LibraryAdapter(),
}


def get_adapter(source_system: str) -> Adapter:
    """按 source_system 取适配器；未知源抛 ValueError。"""
    adapter = _ADAPTERS.get(source_system)
    if adapter is None:
        raise ValueError(f"未知来源系统：{source_system}")
    return adapter


__all__ = ["CONTRACT_FIELDS", "Adapter", "ContractRow", "get_adapter"]
