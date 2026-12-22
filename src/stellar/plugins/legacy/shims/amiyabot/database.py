"""``amiyabot.database`` 兼容垫片：按插件数据目录隔离的 SQLite（懒导入 peewee）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from peewee import (
    AutoField,
    BigIntegerField,
    BooleanField,
    CharField,
    CompositeKey,
    DateTimeField,
    FloatField,
    ForeignKeyField,
    IntegerField,
    Model,
    SmallIntegerField,
    SqliteDatabase,
    TextField,
    fn,
)

from stellar.plugins.legacy.config import _STORE_DIR


class ModelClass(Model):
    """兼容旧版 ``ModelClass`` 基类。"""


def connect_database(db_name: str, is_mysql: bool = False, config: Any = None) -> SqliteDatabase:
    """把旧插件数据库文件落到 ``<store_dir>/state/legacy_db/``，与 Stellar 本体隔离。"""
    store_root = _STORE_DIR.get() or Path("data/plugins")
    base = Path(db_name).name
    if not base.endswith(".db"):
        base = f"{base}.db"
    db_path = store_root / "state" / "legacy_db" / base
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteDatabase(str(db_path))


def table(cls: type[Model]) -> type[Model]:
    """``@table`` 装饰器：自动在隔离 SQLite 库内建表。"""
    db = getattr(cls._meta, "database", None)
    if db is not None:
        if db.is_closed():
            db.connect(reuse_if_open=True)
        db.create_tables([cls], safe=True)
    return cls


def convert_model(instance: Model) -> dict[str, Any]:
    """把 peewee Model 实例转成纯字典。"""
    return dict(getattr(instance, "__data__", {}) or {})


__all__ = [
    "AutoField",
    "BigIntegerField",
    "BooleanField",
    "CharField",
    "CompositeKey",
    "DateTimeField",
    "FloatField",
    "ForeignKeyField",
    "IntegerField",
    "Model",
    "ModelClass",
    "SmallIntegerField",
    "SqliteDatabase",
    "TextField",
    "connect_database",
    "convert_model",
    "fn",
    "table",
]
