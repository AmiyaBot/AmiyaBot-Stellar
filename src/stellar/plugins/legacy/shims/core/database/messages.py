"""``core.database.messages`` 兼容垫片。"""

from __future__ import annotations

from stellar.plugins.legacy.shims.amiyabot.database import (
    CharField,
    IntegerField,
    ModelClass,
    connect_database,
    table,
)

db = connect_database("amiya_message.db")


class MessageBaseModel(ModelClass):
    class Meta:
        database = db


@table
class MessageRecord(MessageBaseModel):
    app_id = CharField(null=True)
    user_id = CharField()
    channel_id = CharField(null=True)
    msg_type = CharField()
    classify = CharField(null=True)
    create_time = IntegerField()


__all__ = ["MessageBaseModel", "MessageRecord", "db"]
