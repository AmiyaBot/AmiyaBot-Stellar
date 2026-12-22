"""``core.database.bot`` 兼容垫片（不依赖旧平台适配器）。"""

from __future__ import annotations

from typing import Optional, Union

from stellar.plugins.legacy.shims.amiyabot.database import (
    BigIntegerField,
    BooleanField,
    CharField,
    FloatField,
    IntegerField,
    ModelClass,
    SmallIntegerField,
    TextField,
    connect_database,
    table,
)

Dict = dict
List = list

db = connect_database("amiya_bot.db")


class BotBaseModel(ModelClass):
    class Meta:
        database = db


@table
class Admin(BotBaseModel):
    account = CharField(unique=True)
    remark = CharField(null=True)

    @classmethod
    def is_super_admin(cls, user_id: str) -> bool:
        return bool(cls.get_or_none(account=user_id))


@table
class BotAccounts(BotBaseModel):
    appid = CharField(unique=True)
    token = CharField(default="")
    private = SmallIntegerField(default=0)
    is_start = SmallIntegerField(default=1)
    is_main = SmallIntegerField(default=0)
    console_channel = CharField(null=True)
    adapter = CharField(default="qq_global")


@table
class FunctionUsed(BotBaseModel):
    function_id = CharField(primary_key=True)
    use_num = IntegerField(default=1)


@table
class DisabledFunction(BotBaseModel):
    function_id = CharField(null=True)
    channel_id = CharField(null=True)


@table
class OperatorIndex(BotBaseModel):
    name = CharField(default="")
    en_name = CharField(default="")
    rarity = CharField(default="")
    classes = CharField(default="")
    classes_sub = CharField(default="")
    classes_code = CharField(default="")
    type = CharField(default="")


@table
class OperatorConfig(BotBaseModel):
    operator_name = CharField()
    operator_type = IntegerField()


@table
class Pool(BotBaseModel):
    pool_name = CharField(unique=True)
    pool_uuid = CharField(null=True, default="")
    pool_description = CharField(null=True, default="")
    pool_image = CharField(null=True, default="")
    limit_pool = IntegerField(default=0)
    is_classicOnly = BooleanField(default=False)
    is_official = BooleanField(default=True)
    pickup_6 = CharField(null=True, default="")
    pickup_6_rate = FloatField(null=True, default=None)
    pickup_s = CharField(null=True, default="")
    pickup_5 = CharField(null=True, default="")
    pickup_5_rate = FloatField(null=True, default=None)
    pickup_s_5 = CharField(null=True, default="")
    pickup_4 = CharField(null=True, default="")
    pickup_4_rate = FloatField(null=True, default=None)
    pickup_s_4 = CharField(null=True, default="")
    pickup_3 = CharField(null=True, default="")
    pickup_3_rate = FloatField(null=True, default=None)
    pickup_s_3 = CharField(null=True, default="")
    pickup_2 = CharField(null=True, default="")
    pickup_2_rate = FloatField(null=True, default=0)
    pickup_s_2 = CharField(null=True, default="")
    pickup_1 = CharField(null=True, default="")
    pickup_1_rate = FloatField(null=True, default=0)
    pickup_s_1 = CharField(null=True, default="")
    version = CharField(null=True, default="")


@table
class TextReplace(BotBaseModel):
    user_id = CharField()
    group_id = CharField()
    origin = TextField()
    replace = TextField()
    in_time = BigIntegerField()
    is_user_only = IntegerField(default=0)
    is_global = IntegerField(default=0)
    is_active = IntegerField(default=1)


@table
class TextReplaceSetting(BotBaseModel):
    text = CharField(unique=True)
    status = IntegerField()


__all__ = [
    "Admin",
    "BigIntegerField",
    "BooleanField",
    "BotAccounts",
    "BotBaseModel",
    "CharField",
    "Dict",
    "DisabledFunction",
    "FloatField",
    "FunctionUsed",
    "IntegerField",
    "List",
    "ModelClass",
    "OperatorConfig",
    "OperatorIndex",
    "Optional",
    "Pool",
    "SmallIntegerField",
    "TextField",
    "TextReplace",
    "TextReplaceSetting",
    "Union",
    "db",
    "table",
]
