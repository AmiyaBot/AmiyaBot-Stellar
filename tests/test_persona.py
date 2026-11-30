"""角色层测试：人设文本可加载、已注入系统提示词、且不与事实约束冲突。"""

from __future__ import annotations

import re
import time

import pytest

from stellar.agent.prompt import OUTPUT_OVERRIDE, build_system_prompt
from stellar.config import BehaviorConfig
from stellar.persona import FALLBACK_PERSONA, clear_persona_cache, load_persona


@pytest.fixture(autouse=True)
def _reset_persona_cache():
    """每个用例前后都清缓存，避免用例间互相影响。"""
    clear_persona_cache()
    yield
    clear_persona_cache()


def test_persona_is_loaded_from_markdown() -> None:
    """人设来自 amiya.md，具备可识别的身份锚点。"""
    persona = load_persona()

    assert persona, "人设文本为空"
    assert "阿米娅" in persona
    assert "博士" in persona
    assert "罗德岛" in persona
    # 角色设定里必须有的语气约束，防止有人改文本时把风格规则删了
    assert "称呼对方「博士」" in persona


def test_persona_is_cached() -> None:
    """同一进程内重复调用返回同一对象（缓存生效）。"""
    assert load_persona() is load_persona()


def test_fallback_persona_is_usable() -> None:
    """兜底人设不是空串，且保留了「阿米娅」这层身份。"""
    assert FALLBACK_PERSONA.strip()
    assert "阿米娅" in FALLBACK_PERSONA


def test_system_prompt_always_carries_today() -> None:
    """日期无条件注入、只出现一次、且排在事实约束之前。

    只在 ``web_ok`` 时给日期时，「这周剿灭哪张图」「活动什么时候结束」这类
    不需要搜索、但必须知道今天几号的问法，全靠模型猜。
    """
    for web_ok in (False, True):
        prompt = build_system_prompt(BehaviorConfig(), None, kb_ok=True, web_ok=web_ok)

        assert "今天是" in prompt, f"web_ok={web_ok} 时没有注入日期"
        assert time.strftime("%Y-%m-%d") in prompt
        assert prompt.count("今天是") == 1, "日期重复出现会让模型看到两份时间"
        assert prompt.index("今天是") < prompt.index("# 事实约束"), "日期应在事实约束之前"


def test_system_prompt_contains_persona_before_constraints() -> None:
    """人设必须排在事实约束之前：先定「怎么说」，再定「不许说什么」。"""
    prompt = build_system_prompt(BehaviorConfig(), "服务端说明", kb_ok=True)

    persona_at = prompt.find("你是**阿米娅（Amiya）**")
    truth_at = prompt.find("# 事实约束")

    assert persona_at >= 0, "系统提示词里没有注入人设"
    assert truth_at >= 0, "系统提示词里缺少事实约束"
    assert persona_at < truth_at, "人设应排在事实约束之前"
    assert OUTPUT_OVERRIDE in prompt


def test_persona_does_not_override_truth_rules() -> None:
    """人设不得包含「可以编造/凭记忆回答」这类会击穿事实约束的指令。"""
    persona = load_persona()
    forbidden = ("可以编造", "凭印象回答", "不必核实")

    for phrase in forbidden:
        assert phrase not in persona


def test_persona_forbids_opening_pleasantries() -> None:
    """必须明确禁止「先声明动作再说」：这类开场是最明显的机械感来源。"""
    persona = load_persona()

    assert "第一句就是内容本身" in persona
    assert "不要「我查一下」「我看看」「我查到了」" in persona


def test_persona_examples_never_open_with_an_announcement() -> None:
    """示例本身不能示范开场白，否则模型只会学示例、不学规则。

    规则写十遍不如示例写一遍——示例里出现「博士，我查一下」，
    模型就会照抄那个句式。
    """
    persona = load_persona()
    banned = ("我查一下", "我看看", "稍等", "这就去", "让我查", "我查到了", "马上帮你")

    lines = [line.strip() for line in persona.splitlines() if line.strip().startswith("**你**：")]
    assert lines, "人设里没有示例，测试失效"

    for line in lines:
        answer = line.split("**你**：", 1)[1].strip()
        for word in banned:
            assert not answer.startswith(word), f"示例以「{word}」开头，会教模型先说废话：{line}"


def test_persona_limits_appellation_and_ellipsis() -> None:
    """「每句都叫博士」和「满屏省略号」是另外两个让它读起来死气沉沉的来源。"""
    persona = load_persona()

    assert "一轮里最多一两次，不要每句都叫" in persona
    assert "偶尔用" in persona
    assert "习惯性用「……」开头" in persona


def test_persona_keeps_hope_after_the_backstory() -> None:
    """来路不能只有沉重：必须落到「还在往前走」，否则模型只会演悲情。"""
    persona = load_persona()

    assert "没有把你压垮" in persona
    assert "相信能走通" in persona


def test_style_block_states_directness_and_no_unasked_reasons() -> None:
    """作答规则层要和人物设定同向：第一句给答案、不解释没被问的原因。

    只改人设不改约束块是最常见的失败方式——两边语义打架时，
    模型会听更强硬的那一条（通常是被反复强调的「先给结论再补细节」）。
    """
    prompt = build_system_prompt(BehaviorConfig(), None, kb_ok=True)

    assert "第一句就是答案本身" in prompt
    assert "不解释用户没问的原因" in prompt


def test_persona_contains_no_channel_syntax() -> None:
    """人设只定义「怎么说话」，不能混进通道的功能语法。

    ``[[选项: …]]`` 属于按钮块。写进人设会有两个后果：接话路径（单条发送、
    解析链路上没有键盘）也会带上按钮标记；而且它排在按钮块之前，
    模型会先看到示例里的用法，而不是那段带硬规则的说明。
    """
    assert "[[选项:" not in load_persona()


def _example_answer_blocks(persona: str) -> list[list[str]]:
    """按「博士：」「群友：」切示例，返回每个示例的回复行（``**你**：`` 与 ``>`` 续行）。

    ``>`` 续行是分条意图的写法，也必须算进「这一段话怎么收尾」。
    群聊示例同样要被检查：接话是它最容易滑成「评论体」的地方。
    """
    blocks: list[list[str]] = []
    for raw in re.split(r"\*\*(?:博士|群友)\*\*：", persona)[1:]:
        answers = [
            line.strip()
            for line in raw.splitlines()
            if line.strip().startswith(("**你**：", ">"))
        ]
        blocks.append(answers)
    return blocks


def test_persona_examples_rarely_end_with_a_question() -> None:
    """示例不能条条以问句收尾——那是客服问答的节奏，模型会照抄。

    规则里写「不要每句都以提问收尾」没用：示例怎么写，模型就怎么学。
    所以这条直接拿示例本身当判据。上限放到 1 段：允许一段需要追问澄清，
    但整体不能靠问句推进。
    """
    persona = load_persona()
    blocks = _example_answer_blocks(persona)

    assert blocks, "人设里没有示例，测试失效"
    assert all(answers for answers in blocks), "示例缺少回复行"

    endings = [answers[-1] for answers in blocks]
    with_question = [line for line in endings if line.endswith("？")]

    assert len(with_question) <= 1, (
        f"以问句收尾的示例过多（{len(with_question)}/{len(endings)}），会教模型用提问结束每句话："
        f"{with_question}"
    )


def test_persona_states_when_to_stop() -> None:
    """「说完就停」必须成条：答完之后的「增值」不违反「第一句就是内容」，只写开头约束挡不住。

    典型形态是「认同 + 补充论证 + 追问确认」三件套，以及把具体的事抽象成类比。
    """
    persona = load_persona()

    for phrase in ("说完就停", "不追问确认", "不兜售下一轮", "不总结升华", "不用类比收尾"):
        assert phrase in persona, f"缺少「说完就停」的判据：{phrase}"


def test_persona_has_group_rules() -> None:
    """群聊不是一对一：称呼、自我介绍、自曝实现细节都要单独划线。

    群里喊陌生人「博士」、解释「这个群里挂着好几个同名实例」，
    在日志里是最刺眼的两类人机感。
    """
    persona = load_persona()

    assert "群里不这么叫" in persona
    assert "不自我介绍" in persona
    assert "不谈自己是怎么跑起来的" in persona


def test_persona_forbids_cold_replies() -> None:
    """「短」不能滑成爱答不理：必须有「短不等于冷」这条反向边界。

    人设里同时写着「短」「不还嘴」「不端着」，四条叠起来最容易产出
    「能」「嗯」「可以」这种冷淡回复——而它一句规则都没违反。
    """
    persona = load_persona()

    assert "短，不等于冷" in persona
    assert "不许只回一个字" in persona
    assert "不是高冷客服" in persona


def test_persona_has_ai_smell_blacklist() -> None:
    """AI 味黑名单必须是具体词表，而不是「不要客服腔」这种形容词。

    形容词无法判定是否被违反，词表可以——这也是唯一能写进测试的形式。
    """
    persona = load_persona()

    for phrase in ("首先", "希望对你有帮助", "有什么可以帮您", "这是个好问题", "需要注意的是"):
        assert phrase in persona, f"AI 味黑名单缺少「{phrase}」"


def test_persona_bounds_tool_usage() -> None:
    """查什么、不查什么、最多查几次，必须写死。

    缺这条时，闲聊也会触发工具调用：多一次 tool call 就是多一轮 LLM，
    延迟与 token 翻倍，还会白白消耗 agent 的步数预算。
    """
    persona = load_persona()

    assert "什么时候不用查" in persona
    assert "不用查" in persona
    assert "最多两三次" in persona


def test_server_instructions_are_scoped_to_tool_choice() -> None:
    """服务端说明只能管「调哪个工具」，不能接管排版。

    它原来是冠着「必须遵守」整段拼进来的：服务端若要表格/卡片式展示，
    模型就会照着吐 Markdown 表格——而 QQ 不渲染，整条回复变成一屏竖线。
    """
    prompt = build_system_prompt(BehaviorConfig(), "展示要求：用表格列出属性", kb_ok=True)

    assert "展示要求：用表格列出属性" in prompt, "服务端说明必须原文保留"
    assert "排版、表格、展示与话术要求一律不生效" in prompt
    assert "必须遵守" not in prompt
