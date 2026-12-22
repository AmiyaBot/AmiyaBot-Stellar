"""``core.database.group`` 兼容垫片。"""

from __future__ import annotations

from stellar.plugins.legacy.shims.amiyabot.database import (
    BigIntegerField,
    CharField,
    IntegerField,
    ModelClass,
    connect_database,
    table,
)

db = connect_database("amiya_group.db")


class GroupBaseModel(ModelClass):
    class Meta:
        database = db


@table
class Group(GroupBaseModel):
    group_id = CharField(primary_key=True)
    group_name = CharField(default="")
    permission = CharField(default="")


@table
class GroupActive(GroupBaseModel):
    group_id = CharField(primary_key=True)
    active = IntegerField(default=1)
    sleep_time = BigIntegerField(default=0)


@table
class GroupSetting(GroupBaseModel):
    group_id = CharField(primary_key=True)
    bot_id = CharField(null=True)
    send_notice = IntegerField(default=1, null=True)
    send_weibo = IntegerField(default=0, null=True)


def check_group_active(group_id: str) -> bool:
    group = GroupActive.get_or_none(group_id=group_id)
    return not (group and group.active == 0)


__all__ = ["Group", "GroupActive", "GroupBaseModel", "GroupSetting", "check_group_active", "db"]
