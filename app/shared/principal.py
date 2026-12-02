"""登录主体：由登录中间件写入 request.state.principal，供 auth/audit/业务模块共享。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Principal:
    """登录主体。

    dept_ids / building_ids 只是数据范围声明，具体判定阈值只能在 service 层使用。
    """

    user_id: str
    role: str
    dept_ids: tuple[str, ...] = ()
    building_ids: tuple[str, ...] = ()
