"""把纯数据拼成框架的发送单元：正文、@ 标签、内联键盘。

三条平台约束决定了这个模块的形状：

1. 群聊的 @ 只支持 markdown 语法 ``<qqbot-at-user id="..." />``，文本协议已废弃；
2. 键盘只能挂在 markdown 消息（``msg_type=2``）上；
3. 键盘的 ``permission.type`` 里 2 是「所有人」，锁人要用 0 + ``specify_user_ids``。

所以「正文 + @ + 按钮」必须是同一条 markdown 消息，不能拆开拼。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

# 内联键盘（按钮）是 2.1.5 补丁版才有的能力：老版本没有这个模块，缺了就退化成纯文本，
# 不能让整个进程起不来。
try:  # pragma: no cover - 取决于安装的框架版本
    from amiyabot.builtin.messageChain.keyboard import (
        Action,
        InlineKeyboard,
        Permission,
        RenderData,
        Row,
    )
    from amiyabot.builtin.messageChain.keyboard import (
        Button as KeyboardButton,
    )

    KEYBOARD_SUPPORTED = True
except ImportError:  # pragma: no cover
    Action = KeyboardButton = InlineKeyboard = Permission = RenderData = Row = None  # type: ignore[assignment,misc]
    KEYBOARD_SUPPORTED = False

from stellar.core.contracts import Button

# 平台上限（QQ 官方）：一行 5 个、最多 5 行、按钮文字 10 字
MAX_BUTTONS_PER_ROW = 5
MAX_BUTTON_ROWS = 5
MAX_BUTTON_LABEL = 10

# keyboard 的 permission.type（官方文档 api-v2/server-inter/message/trans/msg-btn）：
# 0 指定用户可操作 / 1 仅管理者可操作 / 2 所有人可操作 / 3 指定身份组可操作（仅频道）。
# 注意 2 是「所有人」而不是「指定用户」：想把按钮锁给某个人必须用 0 + specify_user_ids。
PERMISSION_SPECIFIED = 0
PERMISSION_ADMIN = 1
PERMISSION_ALL = 2
PERMISSION_ROLE = 3

# 群聊 @ 指定成员。官方文档（api-v2/server-inter/message/trans/text-chain）：
# 群聊的 @用户 **只支持 markdown 消息**，语法 ``<qqbot-at-user id="member_openid" />``；
# 老的文本协议 ``<@openid>``（框架 ``Chain.at()`` 用的就是它）已标记弃用。
AT_TEMPLATE = '<qqbot-at-user id="{user_id}" />'


def _at_tag(user_id: str) -> str:
    return AT_TEMPLATE.format(user_id=user_id)


def put_text(chain: Any, text: str, keyboard: Any, at_id: str = "") -> bool:
    """把正文放进 chain，返回 ``False`` 表示框架不支持 markdown（有元素被丢掉）。

    需要 @ 或带键盘时必须走 markdown 消息（``msg_type=2``）：平台只在这类消息里认
    ``<qqbot-at-user>`` 与 ``keyboard``。@ 与正文之间留一个空格，客户端才会把它们排在同一行。
    """
    needs_markdown = keyboard is not None or bool(at_id)
    if needs_markdown and hasattr(chain, "markdown_content"):
        chain.markdown_content(f"{_at_tag(at_id)} {text}" if at_id else text, keyboard=keyboard)
        return True

    if not needs_markdown:
        chain.text(text, auto_convert=False)
        return True

    if at_id:
        # 老框架没有 markdown_content：退回框架自带 At（弃用协议，但总比一句都不 @ 好）
        chain.at(at_id)
    chain.text(text, auto_convert=False)
    return keyboard is None  # 键盘没法退化，丢了就是丢了


def _button_permission(owner_id: str) -> Any:
    """按钮权限对象：给了 ``owner_id`` 就只允许他点，否则退回「所有人可点」。"""
    if owner_id:
        return Permission(type=PERMISSION_SPECIFIED, specify_role_ids=[], specify_user_ids=[owner_id])
    return Permission(type=PERMISSION_ALL, specify_role_ids=[], specify_user_ids=[])


def build_inline_keyboard(appid: str, rows: Sequence[Sequence[Button]], *, owner_id: str = "") -> Any:
    """把按行分好的按钮转成框架的 ``InlineKeyboard``；不支持时返回 ``None``。

    ``action.type=1`` 是**回调**按钮：点击会推 ``INTERACTION_CREATE``，
    机器人拿到 ``action.data`` 后当作「用户说了这句话」继续处理。
    （``type=2`` 是「往输入框里塞 @bot 文本」，还得用户自己按发送，体验差一截。）

    ``owner_id`` 是这条回复针对的用户 openid（群聊为群成员 openid）：
    非空时按钮只允许他点，别人点了客户端直接拦下，平台也不会给我们推事件。
    """
    if not KEYBOARD_SUPPORTED or not rows:
        return None

    keyboard = InlineKeyboard(bot_appid=int(appid) if appid.isdigit() else appid)
    permission = _button_permission(owner_id)

    for row_index, row_buttons in enumerate(list(rows)[:MAX_BUTTON_ROWS]):
        buttons = []
        for index, button in enumerate(list(row_buttons)[:MAX_BUTTONS_PER_ROW]):
            label = (button.label or button.data)[:MAX_BUTTON_LABEL]
            buttons.append(
                KeyboardButton(
                    id=f"b{row_index}{index}",
                    render_data=RenderData(label=label, visited_label=label, style=1),
                    action=Action(
                        type=1,
                        data=button.data or label,
                        click_limit=0,  # 已废弃字段，0 = 不限次数
                        unsupport_tips="请升级到最新版 QQ 再点按钮",
                        permission=permission,
                    ),
                )
            )
        if buttons:
            keyboard.rows.append(Row(buttons=buttons))

    return keyboard


__all__ = [
    "AT_TEMPLATE",
    "KEYBOARD_SUPPORTED",
    "MAX_BUTTON_LABEL",
    "MAX_BUTTON_ROWS",
    "MAX_BUTTONS_PER_ROW",
    "PERMISSION_ADMIN",
    "PERMISSION_ALL",
    "PERMISSION_ROLE",
    "PERMISSION_SPECIFIED",
    "build_inline_keyboard",
    "put_text",
]
