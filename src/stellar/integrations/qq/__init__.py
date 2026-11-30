"""QQ 集成：全域机器人适配器胶水（唯一允许 ``import amiyabot`` 的包）。

``stellar.gateway``（装配与事件注册）**不在**这个包里——它要用会话层，属于装配层；
这里只有「纯数据 ↔ 框架对象」的翻译：

- :mod:`stellar.integrations.qq.channel` 回复通道与按钮回应；
- :mod:`stellar.integrations.qq.chain` 正文 / @ / 内联键盘的构造；
- :mod:`stellar.integrations.qq.state` 群维度配置的探测与缓存；
- :mod:`stellar.integrations.qq.groupinfo` 群名称解析与缓存（控制台展示用）；
- :mod:`stellar.integrations.qq.payload` 事件体归一化。

四态判定不在任何一处胶水里，它是 ``stellar.conversation.trigger`` 的纯数据逻辑。
"""

from stellar.integrations.qq.channel import AmiyaBotReplyChannel, InteractionReplyResponder

__all__ = ["AmiyaBotReplyChannel", "InteractionReplyResponder"]
