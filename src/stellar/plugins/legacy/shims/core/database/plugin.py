"""``core.database.plugin`` 兼容垫片。"""

from __future__ import annotations

from stellar.plugins.legacy.shims.amiyabot.database import (
    AutoField,
    CharField,
    CompositeKey,
    DateTimeField,
    ModelClass,
    TextField,
    connect_database,
    table,
)

db = connect_database("amiya_plugin.db")


class PluginBaseModel(ModelClass):
    class Meta:
        database = db


@table
class PluginConfiguration(PluginBaseModel):
    plugin_id = CharField()
    channel_id = CharField()
    json_config = TextField()
    version = CharField()

    class Meta:
        primary_key = CompositeKey("plugin_id", "channel_id")


@table
class PluginConfigurationAudit(PluginBaseModel):
    id = AutoField()
    plugin_id = CharField()
    channel_id = CharField(null=True)
    audit_time = DateTimeField()
    audit_reason = CharField()
    version = CharField()


__all__ = ["PluginBaseModel", "PluginConfiguration", "PluginConfigurationAudit", "db"]
