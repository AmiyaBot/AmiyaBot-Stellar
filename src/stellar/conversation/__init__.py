"""会话层：会话键与记忆、长文本分片、触发判定、群聊旁听、单条消息编排。"""

from stellar.conversation.ambient import (
    AmbientBuffer,
    AmbientEntry,
    AmbientWatcher,
    ParticipationDecision,
    ParticipationGate,
    format_transcript,
)
from stellar.conversation.groupkb import GroupKBStore, GroupKnowledge, GroupNote
from stellar.conversation.memory import TRUNCATE_MARKER, SessionMemory, build_session_key
from stellar.conversation.pipeline import (
    CMD_HELP,
    CMD_RESET,
    HELP_REPLY,
    IMAGE_REPLY,
    RESET_REPLY,
    Pipeline,
    SessionGate,
)
from stellar.conversation.reply import ListReplyChannel, send_chunks, split_text
from stellar.conversation.trigger import (
    TRIGGER_AMBIENT,
    TRIGGER_DIRECT,
    TRIGGER_IGNORE,
    TRIGGER_MENTION,
    Trigger,
    build_context,
    classify,
)

__all__ = [
    "CMD_HELP",
    "CMD_RESET",
    "HELP_REPLY",
    "IMAGE_REPLY",
    "RESET_REPLY",
    "TRIGGER_AMBIENT",
    "TRIGGER_DIRECT",
    "TRIGGER_IGNORE",
    "TRIGGER_MENTION",
    "TRUNCATE_MARKER",
    "AmbientBuffer",
    "AmbientEntry",
    "AmbientWatcher",
    "GroupKBStore",
    "GroupKnowledge",
    "GroupNote",
    "ListReplyChannel",
    "ParticipationDecision",
    "ParticipationGate",
    "Pipeline",
    "SessionGate",
    "SessionMemory",
    "Trigger",
    "build_context",
    "build_session_key",
    "classify",
    "format_transcript",
    "send_chunks",
    "split_text",
]
