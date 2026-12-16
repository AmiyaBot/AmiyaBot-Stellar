"""``core.database.user`` 兼容垫片。"""

from __future__ import annotations

import json
from typing import Any

from stellar.plugins.legacy.shims.amiyabot.database import (
    BooleanField,
    CharField,
    ForeignKeyField,
    IntegerField,
    ModelClass,
    TextField,
    connect_database,
    convert_model,
    table,
)

db = connect_database("amiya_user.db")


class UserBaseModel(ModelClass):
    class Meta:
        database = db


@table
class User(UserBaseModel):
    user_id = CharField(primary_key=True)
    nickname = CharField(null=True)
    message_num = IntegerField(default=0)
    black = IntegerField(default=0)


@table
class UserInfo(UserBaseModel):
    user_id = ForeignKeyField(User, column_name="user_id", on_delete="CASCADE")
    user_feeling = IntegerField(default=0)
    user_mood = IntegerField(default=15)
    sign_date = CharField(null=True)
    sign_times = IntegerField(default=0)
    jade_point = IntegerField(default=0)
    jade_point_max = IntegerField(default=0)
    meta_json = TextField(default="{}")

    @classmethod
    def get_user(cls, user_id: str) -> UserInfo:
        User.get_or_create(user_id=user_id)
        return cls.get_or_create(user_id=user_id)[0]

    @classmethod
    def get_meta_value(cls, user_id: str, key: str) -> Any:
        user = cls.get_user(user_id)
        meta = json.loads(user.meta_json or "{}")
        return meta.get(key, {})

    @classmethod
    def set_meta_value(cls, user_id: str, key: str, data: Any) -> None:
        user = cls.get_user(user_id)
        meta = json.loads(user.meta_json or "{}")
        if len(json.dumps(data)) > 20 * 1024:
            return None
        meta[key] = data
        dumped = json.dumps(meta)
        if len(dumped) > 1024 * 1024:
            return None
        cls.update(meta_json=dumped).where(cls.user_id == user.user_id).execute()

    @classmethod
    def get_user_info(cls, user_id: str) -> dict[str, Any]:
        return {
            "user": convert_model(User.get_or_create(user_id=user_id)[0]),
            "user_info": convert_model(cls.get_or_create(user_id=user_id)[0]),
            "user_gacha_info": convert_model(UserGachaInfo.get_or_create(user_id=user_id)[0]),
            "operator_box": convert_model(OperatorBox.get_or_create(user_id=user_id)[0]),
        }

    @classmethod
    def add_jade_point(cls, user_id: str, point: int, point_max: int) -> None:
        user = cls.get_user(user_id)
        surplus = point_max - user.jade_point_max
        if surplus <= 0:
            return None
        delta = min(point, surplus)
        cls.update(
            jade_point=cls.jade_point + delta,
            jade_point_max=cls.jade_point_max + delta,
        ).where(cls.user_id == user_id).execute()


@table
class UserGachaInfo(UserBaseModel):
    user_id = ForeignKeyField(User, column_name="user_id", on_delete="CASCADE")
    coupon = IntegerField(default=50)
    gacha_break_even = IntegerField(default=0)
    use_custom_gacha_pool = BooleanField(default=False)
    gacha_pool = IntegerField(default=1)
    custom_gacha_pool = CharField(default="")


@table
class OperatorBox(UserBaseModel):
    user_id = CharField()
    operator = TextField(default="")


__all__ = ["OperatorBox", "User", "UserBaseModel", "UserGachaInfo", "UserInfo", "db"]
