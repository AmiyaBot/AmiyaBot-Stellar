"""``core.database`` 兼容垫片（统一按隔离 SQLite 模式运行）。"""

config: dict[str, object] = {}
is_mysql: bool = False

__all__ = ["config", "is_mysql"]
