"""控制台模型配置（预设、角色组合、默认模型与连通测试）State Mixin。"""

from __future__ import annotations

import re
import sys
from http import HTTPStatus
from typing import Any

import yaml
from pydantic import ValidationError

from stellar.config import (
    LLM_ROLES,
    ROLE_LABELS,
    LLMConfig,
    ProfilesSection,
    check_profiles,
    fold_profiles,
    normalize_legacy_provider,
)
from stellar.config.models import DEFAULT_PRESET_ID, DEFAULT_PRESET_NAME
from stellar.core.logging import get_logger
from stellar.webui.probe import chat_probe
from stellar.webui.schema import describe_profile_fields
from stellar.webui.yamlpatch import ConfigDocument, render_section, write_config

_log = get_logger(stage="webui")
_PROFILE_LLM_FIELDS = frozenset(LLMConfig.model_fields)
_PATH_RE = re.compile(
    r"^(?:"
    r"secrets\.[\w]+|webui\.[\w]+|[\w]+\.[\w]+"
    r"|mcp\.servers\[\d+\]\.[\w]+"
    r"|profiles\.items\[\d+\]\.(?:id|name|llm\.[\w]+)"
    r"|profiles\.role_presets\[(?:\d+|default)\]\.(?:id|name|roles\.[\w]+|downgrade\.[\w]+)"
    r"|profiles\.(?:active|group_default_preset|direct_default_preset)"
    r"|profiles\.bindings\[\d+\]\.(?:group|preset)"
    r"|profiles\.direct_bindings\[\d+\]\.(?:user|preset)"
    r")$"
)
_PROFILES_HEADER = """\
# ----------------------------------------------------------------------------
# 模型配置（由控制台维护）：模型预设 + 角色预设 + 群/私聊绑定
#   items[]          模型预设：provider / model / key / 温度 / 思考档位
#   role_presets[]   角色预设：模型组合 + 每日轮数降级；default 为内置默认预设
#   group_default_preset / direct_default_preset  各类会话的默认角色预设
#   bindings[].preset        群绑定哪套角色预设
#   direct_bindings[].preset 私聊用户绑定哪套角色预设
#   在控制台「模型配置 / 群聊管理 / 单聊管理」页保存会重写本段，段外内容不受影响
# ----------------------------------------------------------------------------"""
_CHOICE_FOLLOW_DEFAULT = "不指定（跟随默认角色预设对话模型）"
_MODEL_REF_STICKERS = "表情包打标"
_MODEL_REF_VIDEO = "视频理解"
_MISSING_API_KEY = "没有可用的 API Key：请先填这一套模型的 API Key"
_MISSING_MODEL = "还没有填模型名"
_MISSING_PROFILE = "没有这套模型配置：{profile_id}"
_DEFAULT_PRESET_PROTECTED = {"path": "profiles.role_presets", "message": "默认角色预设不可删除"}


def _issue(text: str, level: str) -> dict[str, str]:
    """把 ``"mcp.servers[0].url：必填"`` 拆成可定位的 ``{path, message}``。

    pydantic 的 ``loc`` 是点号分隔的（``mcp.servers.0.url``），这里归一成
    界面使用的方括号下标，否则服务端字段的错误挂不到任何输入框上。
    """
    head, sep, tail = text.partition("：")
    path = re.sub(r"\.(\d+)\.", r"[\1].", head.strip())
    if sep and _PATH_RE.match(path):
        return {"path": path, "message": tail.strip() or text, "level": level}
    return {"path": "", "message": text, "level": level}


def _mask(value: str) -> dict[str, Any]:
    """密钥只告诉界面「有没有设置」与「最后四位」，不回传原文。"""
    text = value or ""
    if not text:
        return {"set": False, "hint": ""}
    hint = f"尾号 {text[-4:]}" if len(text) >= 8 else "已设置"
    return {"set": True, "hint": hint}


def _downgrade_view(value: Any) -> dict[str, Any]:
    """把降级配置归一成稳定的展示形状（坏值退回关闭状态）。"""
    block = value if isinstance(value, dict) else {}
    raw_turns = block.get("max_turns", 0)
    try:
        max_turns = max(0, int(raw_turns or 0))
    except (TypeError, ValueError):
        max_turns = 0
    window = str(block.get("window") or "daily").strip() or "daily"
    return {
        "enabled": bool(block.get("enabled", False)),
        "model": str(block.get("model") or "").strip(),
        "max_turns": max_turns,
        "window": window,
    }


def _profile_choices(raw: dict[str, Any]) -> list[dict[str, str]]:
    """「学习模型配置」下拉的候选：留空跟随默认角色预设对话模型，其余是模型预设。

    从原始 yaml 读而不是从运行中的 settings：控制台看到的是文件里的现状，
    刚加进去、还没重载的模型配置也要能选中。
    """
    choices = [{"value": "", "label": _CHOICE_FOLLOW_DEFAULT}]
    folded = fold_profiles(raw.get("profiles"), raw.get("llm"))
    for entry in folded.get("items") or []:
        if not isinstance(entry, dict):
            continue
        profile_id = str(entry.get("id") or "").strip()
        if not profile_id:
            continue
        name = str(entry.get("name") or "").strip()
        choices.append({"value": profile_id, "label": f"{name}（{profile_id}）" if name else profile_id})
    return choices


def _next_profile_id(used: set[str]) -> str:
    """给新建的模型预设分配 ``p1`` / ``p2``…；只保证本次提交内不重复。"""
    index = 1
    while f"p{index}" in used:
        index += 1
    return f"p{index}"


def _next_preset_id(used: set[str]) -> str:
    """给新建的角色预设分配 ``rp1`` / ``rp2``…；只保证本次提交内不重复。"""
    index = 1
    while f"rp{index}" in used:
        index += 1
    return f"rp{index}"


def _llm_from_raw(raw: dict[str, Any]) -> LLMConfig:
    """从文件里的 ``llm`` 段尽力取一份模型参数（只用于旧配置兼容判断）。"""
    block = raw.get("llm")
    try:
        return LLMConfig.model_validate(block if isinstance(block, dict) else {})
    except ValidationError:
        return LLMConfig()


def _member_ids(folded: dict[str, Any], key: str, field: str, preset_id: str) -> list[str]:
    """折叠结构里引用某预设的成员（校验失败时仍能把绑定关系显示出来）。"""
    result: list[str] = []
    for entry in folded.get(key) or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("preset") or "").strip() != preset_id:
            continue
        value = str(entry.get(field) or "").strip()
        if value:
            result.append(value)
    return result


class _ProfilesStateMixin:
    """模型预设、角色组合、默认模型视图与测试连接方法集。"""

    @staticmethod
    def _llm_view(llm: dict[str, Any]) -> dict[str, Any]:
        """一套模型参数的展示形态（模型项共用，明文 key 只给掩码）。"""
        provider, base_url = normalize_legacy_provider(
            str(llm.get("provider") or "openai"),
            str(llm.get("base_url") or ""),
        )
        return {
            "provider": provider,
            "model": str(llm.get("model") or ""),
            "base_url": base_url or "",
            "vision_model": str(llm.get("vision_model") or ""),
            "temperature": llm.get("temperature", 0.3),
            "max_tokens": llm.get("max_tokens", 0),
            "thinking": str(llm.get("thinking") or ""),
            "reasoning_effort": str(llm.get("reasoning_effort") or ""),
            "timeout_s": llm.get("timeout_s", 60.0),
            "max_retries": llm.get("max_retries", 2),
            "proxy_enabled": bool(llm.get("proxy_enabled", False)),
            "proxy": str(llm.get("proxy") or ""),
            "cache": bool(llm.get("cache", False)),
            "cache_ttl_s": llm.get("cache_ttl_s", 3600.0),
            "billing_cache_hit": llm.get("billing_cache_hit"),
            "billing_cache_miss": llm.get("billing_cache_miss"),
            "billing_output": llm.get("billing_output"),
            "billing_offpeak_cache_hit": llm.get("billing_offpeak_cache_hit"),
            "billing_offpeak_cache_miss": llm.get("billing_offpeak_cache_miss"),
            "billing_offpeak_output": llm.get("billing_offpeak_output"),
            "billing_peak_hours": llm.get("billing_peak_hours", ""),
            "billing_peak_days": llm.get("billing_peak_days", ""),
            "api_key": _mask(str(llm.get("api_key") or "")),
        }

    def profiles_view(self) -> dict[str, Any]:
        """模型配置页与群聊管理页的全部数据：文件里的现值 + 掩码 + 问题 + 字段表。

        刻意读**文件**而不是启动期的 :class:`Settings`：保存后不重启也要看到
        刚写进去的内容，否则用户会以为保存失败了。旧写法（``default`` / ``roles``
        / 群绑模型预设）在读的时候折叠成新结构，页面永远只呈现一套形状。
        """
        _text, meta = self.read_text()
        raw, parse_error = self._read_parsed()
        folded = fold_profiles(raw.get("profiles"), raw.get("llm"))

        issues: list[dict[str, str]] = []
        section = ProfilesSection()
        if not parse_error:
            try:
                section = ProfilesSection.model_validate(folded)
                issues = [_issue(item, "invalid") for item in check_profiles(section)]
            except ValidationError as exc:
                for error in exc.errors():
                    location = ".".join(str(part) for part in (error.get("loc") or ()))
                    issues.append(_issue(f"profiles.{location}：{error.get('msg', '取值非法')}", "invalid"))

        models: list[dict[str, Any]] = []
        for entry in folded["items"]:
            if not isinstance(entry, dict):
                continue
            llm = entry.get("llm")
            llm = llm if isinstance(llm, dict) else {}
            models.append(
                {
                    "id": str(entry.get("id") or ""),
                    "name": str(entry.get("name") or ""),
                    **self._llm_view(llm),
                    # 哪个组合 / 全局功能在用它——删之前先看这里
                    "used_by": [],
                }
            )
        model_index = {item["id"]: item for item in models}

        bindings: list[dict[str, str]] = []
        for entry in folded["bindings"]:
            if not isinstance(entry, dict):
                continue
            group = str(entry.get("group") or "").strip()
            if not group:
                continue
            bindings.append({"group": group, "preset": str(entry.get("preset") or "").strip()})

        direct_bindings: list[dict[str, str]] = []
        for entry in folded["direct_bindings"]:
            if not isinstance(entry, dict):
                continue
            user = str(entry.get("user") or "").strip()
            if not user:
                continue
            direct_bindings.append({"user": user, "preset": str(entry.get("preset") or "").strip()})

        role_presets: list[dict[str, Any]] = []
        for entry in folded["role_presets"]:
            if not isinstance(entry, dict):
                continue
            preset_id = str(entry.get("id") or "").strip()
            roles = entry.get("roles") if isinstance(entry.get("roles"), dict) else {}
            name = str(entry.get("name") or "").strip() or (
                DEFAULT_PRESET_NAME if preset_id == DEFAULT_PRESET_ID else preset_id
            )
            groups = section.groups_of_preset(preset_id) if section.role_presets else _member_ids(
                folded, "bindings", "group", preset_id
            )
            directs = section.directs_of_preset(preset_id) if section.role_presets else _member_ids(
                folded, "direct_bindings", "user", preset_id
            )
            role_presets.append(
                {
                    "id": preset_id,
                    "name": name,
                    "builtin": preset_id == DEFAULT_PRESET_ID,
                    "roles": {role: str(roles.get(role) or "").strip() for role in LLM_ROLES},
                    "downgrade": _downgrade_view(entry.get("downgrade")),
                    "groups": groups,
                    "directs": directs,
                }
            )
        role_presets.sort(key=lambda item: 0 if item["builtin"] else 1)

        for preset in role_presets:
            for role, model_id in preset["roles"].items():
                if not model_id:
                    continue
                hit = model_index.get(model_id)
                if hit is not None:
                    hit["used_by"].append(
                        {"preset": preset["id"], "name": preset["name"] or preset["id"], "role": role}
                    )
            downgrade_model = preset["downgrade"]["model"]
            if downgrade_model:
                hit = model_index.get(downgrade_model)
                if hit is not None:
                    hit["used_by"].append(
                        {"preset": preset["id"], "name": preset["name"] or preset["id"], "role": "downgrade"}
                    )

        for section_name, field_key, label, role in (
            ("stickers", "learn_profile", _MODEL_REF_STICKERS, "learn_profile"),
            ("video", "profile", _MODEL_REF_VIDEO, "profile"),
        ):
            block = raw.get(section_name)
            if not isinstance(block, dict):
                continue
            model_id = str(block.get(field_key) or "").strip()
            if not model_id:
                continue
            hit = model_index.get(model_id)
            if hit is not None:
                hit["used_by"].append({"preset": "", "name": label, "role": role})

        default_preset = section.default_preset()
        effective = {
            role: (default_preset.roles.get(role) if default_preset is not None else "")
            for role in LLM_ROLES
        }

        return {
            "ok": True,
            "meta": {**meta, "parse_error": parse_error},
            "models": models,
            # 角色组合：页面上的「角色配置预设」；default 永远排第一
            "role_presets": role_presets,
            "group_default_preset": section.group_default_preset,
            "direct_default_preset": section.direct_default_preset,
            "active": section.group_default_preset,
            # 生效组合解析出来的角色派发：空串表示沿用默认角色预设
            "effective": effective,
            "bindings": bindings,
            "direct_bindings": direct_bindings,
            "role_labels": [{"id": role, "label": ROLE_LABELS[role]} for role in LLM_ROLES],
            # 群绑定只能选「群风格已记录」的群：至少说明这个群有历史、不是凭空填的 id
            "style_groups": self._style_groups(),
            "fields": describe_profile_fields(),
            "issues": issues,
        }

    def save_profiles(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """校验并整段重写 ``profiles``；其余段落逐字节不动。

        ``api_key`` 的约定：字段**缺省** = 保持原值（界面不回显密钥），
        显式传空串 = 清空，传非空 = 覆盖。
        """
        with self.lock:
            text, _meta = self.read_text()
            try:
                loaded = yaml.safe_load(text)
            except yaml.YAMLError as exc:
                return HTTPStatus.CONFLICT, {
                    "ok": False,
                    "message": f"当前 config.yaml 无法解析，先手工修好再保存：{exc}",
                }
            raw = loaded if isinstance(loaded, dict) else {}

            existing_block = raw.get("profiles")
            existing_block = existing_block if isinstance(existing_block, dict) else {}
            existing = fold_profiles(existing_block, raw.get("llm"))
            old_models = {
                str(entry["id"]): entry
                for entry in existing["items"]
                if isinstance(entry, dict) and entry.get("id")
            }
            existing_presets = {
                str(entry["id"]) for entry in existing["role_presets"] if isinstance(entry, dict) and entry.get("id")
            }
            old_presets = {
                str(entry["id"]): entry
                for entry in existing["role_presets"]
                if isinstance(entry, dict) and entry.get("id")
            }

            # 缺哪个键就保留哪个：接口可以被单独调用（只改默认组合 / 只改绑定），
            # 不能因为请求里没带 models 就把整段删掉。
            replace_models = isinstance(payload.get("models"), list)
            models_payload = payload["models"] if replace_models else existing["items"]
            replace_presets = isinstance(payload.get("role_presets"), list)
            presets_payload = payload["role_presets"] if replace_presets else existing["role_presets"]
            replace_bindings = isinstance(payload.get("bindings"), list)
            bindings_payload = payload["bindings"] if replace_bindings else existing["bindings"]
            replace_direct_bindings = isinstance(payload.get("direct_bindings"), list)
            direct_bindings_payload = (
                payload["direct_bindings"] if replace_direct_bindings else existing["direct_bindings"]
            )

            if replace_presets and not any(
                isinstance(entry, dict) and str(entry.get("id") or "").strip() == DEFAULT_PRESET_ID
                for entry in presets_payload
            ):
                return HTTPStatus.UNPROCESSABLE_ENTITY, {
                    "ok": False,
                    "issues": [dict(_DEFAULT_PRESET_PROTECTED)],
                }

            if "group_default_preset" in payload:
                group_default = str(payload.get("group_default_preset") or "").strip()
            elif "active" in payload:
                group_default = str(payload.get("active") or "").strip()
            else:
                group_default = str(existing.get("group_default_preset") or "").strip()
            if "direct_default_preset" in payload:
                direct_default = str(payload.get("direct_default_preset") or "").strip()
            else:
                direct_default = str(existing.get("direct_default_preset") or "").strip()

            used: set[str] = set()
            built: list[dict[str, Any]] = []
            for index, entry in enumerate(models_payload):
                if not isinstance(entry, dict):
                    continue
                profile_id = str(entry.get("id") or "").strip() or _next_profile_id(used | set(old_models))
                if profile_id in used:
                    return HTTPStatus.UNPROCESSABLE_ENTITY, {
                        "ok": False,
                        "message": f"模型预设 id 重复：{profile_id}",
                        "issues": [
                            {
                                "path": f"profiles.items[{index}].id",
                                "message": "id 必须唯一",
                                "level": "invalid",
                            }
                        ],
                    }
                used.add(profile_id)

                raw_llm = entry.get("llm")
                if isinstance(raw_llm, dict):
                    submitted = dict(raw_llm)
                    if replace_models:
                        unknown = sorted(set(submitted) - _PROFILE_LLM_FIELDS)
                        if unknown:
                            return HTTPStatus.BAD_REQUEST, {
                                "ok": False,
                                "message": f"模型预设 {profile_id} 含未知字段：{', '.join(unknown)}",
                            }
                elif raw_llm is not None:
                    return HTTPStatus.BAD_REQUEST, {
                        "ok": False,
                        "message": f"模型预设 {profile_id} 的 llm 应当是字段表",
                    }
                else:
                    if replace_models:
                        allowed_top = {"id", "name", "used_by"} | _PROFILE_LLM_FIELDS
                        unknown = sorted(key for key in entry if key not in allowed_top)
                        if unknown:
                            return HTTPStatus.BAD_REQUEST, {
                                "ok": False,
                                "message": f"模型预设 {profile_id} 含未知字段：{', '.join(unknown)}",
                            }
                    submitted = {key: entry[key] for key in _PROFILE_LLM_FIELDS if key in entry}

                old = old_models.get(profile_id)
                old_llm = old.get("llm") if isinstance(old, dict) and isinstance(old.get("llm"), dict) else {}
                # 手写的高级字段（stop_sequences / extra_body / join_*）不在界面上，
                # 按 id 合并保留；界面上有的字段以提交值为准（空串表示清空）。
                llm = {**old_llm, **{key: value for key, value in submitted.items() if key in _PROFILE_LLM_FIELDS}}
                built.append(
                    {
                        "id": profile_id,
                        "name": str(entry.get("name") or "").strip() or profile_id,
                        "llm": llm,
                    }
                )

            used_presets: set[str] = set()
            presets: list[dict[str, Any]] = []
            for index, entry in enumerate(presets_payload):
                if not isinstance(entry, dict):
                    continue
                preset_id = str(entry.get("id") or "").strip() or _next_preset_id(
                    used_presets | existing_presets
                )
                if preset_id in used_presets:
                    return HTTPStatus.UNPROCESSABLE_ENTITY, {
                        "ok": False,
                        "message": f"角色预设 id 重复：{preset_id}",
                        "issues": [
                            {
                                "path": f"profiles.role_presets[{index}].id",
                                "message": "id 必须唯一",
                                "level": "invalid",
                            }
                        ],
                    }
                used_presets.add(preset_id)

                roles_raw = entry.get("roles")
                roles_raw = roles_raw if isinstance(roles_raw, dict) else {}
                if replace_presets:
                    unknown_roles = sorted(set(roles_raw) - set(LLM_ROLES))
                    if unknown_roles:
                        return HTTPStatus.BAD_REQUEST, {
                            "ok": False,
                            "message": f"角色预设 {preset_id} 含未知角色：{', '.join(unknown_roles)}",
                        }
                name = str(entry.get("name") or "").strip()
                if not name:
                    name = DEFAULT_PRESET_NAME if preset_id == DEFAULT_PRESET_ID else preset_id
                preset_built: dict[str, Any] = {
                    "id": preset_id,
                    "name": name,
                    "roles": {role: str(roles_raw.get(role) or "").strip() for role in LLM_ROLES},
                }
                if isinstance(entry.get("downgrade"), dict):
                    downgrade_payload = dict(entry["downgrade"])
                else:
                    old_preset = old_presets.get(preset_id) or {}
                    downgrade_payload = (
                        old_preset.get("downgrade") if isinstance(old_preset.get("downgrade"), dict) else {}
                    )
                if downgrade_payload:
                    preset_built["downgrade"] = downgrade_payload
                presets.append(preset_built)

            bindings: list[dict[str, Any]] = []
            for entry in bindings_payload:
                if not isinstance(entry, dict):
                    continue
                group = str(entry.get("group") or "").strip()
                if not group:
                    continue
                bindings.append({"group": group, "preset": str(entry.get("preset") or "").strip()})

            direct_bindings: list[dict[str, Any]] = []
            for entry in direct_bindings_payload:
                if not isinstance(entry, dict):
                    continue
                user = str(entry.get("user") or entry.get("user_id") or "").strip()
                if not user:
                    continue
                direct_bindings.append({"user": user, "preset": str(entry.get("preset") or "").strip()})

            try:
                section = ProfilesSection.model_validate(
                    {
                        "items": built,
                        "role_presets": presets,
                        "group_default_preset": group_default,
                        "direct_default_preset": direct_default,
                        "bindings": bindings,
                        "direct_bindings": direct_bindings,
                    }
                )
            except ValidationError as exc:
                issues = []
                for error in exc.errors():
                    location = ".".join(str(part) for part in (error.get("loc") or ()))
                    issues.append(_issue(f"profiles.{location}：{error.get('msg', '取值非法')}", "invalid"))
                return HTTPStatus.UNPROCESSABLE_ENTITY, {
                    "ok": False,
                    "message": "模型配置里有非法项",
                    "issues": issues,
                }

            issues = [_issue(item, "invalid") for item in check_profiles(section)]
            if issues:
                return HTTPStatus.UNPROCESSABLE_ENTITY, {
                    "ok": False,
                    "message": "按启动期的规则校验没通过",
                    "issues": issues,
                }

            # exclude_none：null 在这里等于「用默认」，写出来只是噪声。
            block = render_section("profiles", section.model_dump(exclude_unset=True, exclude_none=True))
            document = ConfigDocument(text)
            document.replace_section("profiles", block, header=_PROFILES_HEADER)
            if not document.changed:
                return HTTPStatus.OK, {"ok": True, "changed": False, "view": self.profiles_view()}

            try:
                backup = write_config(self.config_path, document.text, self.backup_dir)
                self.invalidate_parsed_cache()
            except OSError as exc:
                return HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": f"写盘失败：{exc}"}

            _log.info(
                f"profiles saved path={self.config_path} models={len(section.items)} "
                f"presets={len(section.role_presets)} bindings={len(section.bindings)} "
                f"direct_bindings={len(section.direct_bindings)} "
                f"group_default={section.group_default_preset or DEFAULT_PRESET_ID} "
                f"direct_default={section.direct_default_preset or DEFAULT_PRESET_ID} "
                f"backup={backup.name if backup else '-'}"
            )
            reload = self._reload()
            return HTTPStatus.OK, {
                "ok": True,
                "changed": True,
                "backup": str(backup) if backup else "",
                "reload": reload,
                "restart_required": not reload.get("ok") or bool(reload.get("restart")),
                # 视图在热更之后再取：模型配置卡要显示刚刚换成的那套
                "view": self.profiles_view(),
            }

    def test_profile(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """用提交值（或已存配置）发一次最小补全，验证端点、密钥与模型能不能通。

        读**文件**而不是运行中的 :class:`Settings`：刚保存、还没重启的配置也要能测。
        这套模型的 key 自己维护，不从顶层 ``llm`` 回退。
        """
        target = str(payload.get("id") or "").strip()
        draft = payload.get("llm")
        draft = draft if isinstance(draft, dict) else {}
        if not draft:
            draft = {key: payload[key] for key in _PROFILE_LLM_FIELDS if key in payload}

        raw = self._read_parsed()[0]
        stored: dict[str, Any] = {}
        if target:
            folded = fold_profiles(raw.get("profiles"), raw.get("llm"))
            entry = next(
                (
                    item
                    for item in folded.get("items") or []
                    if isinstance(item, dict) and str(item.get("id") or "").strip() == target
                ),
                None,
            )
            if entry is None:
                return HTTPStatus.NOT_FOUND, {
                    "ok": False,
                    "message": _MISSING_PROFILE.format(profile_id=target),
                }
            entry_llm = entry.get("llm") if isinstance(entry, dict) else None
            stored = dict(entry_llm) if isinstance(entry_llm, dict) else {}
        stored.update({key: value for key, value in draft.items() if key in _PROFILE_LLM_FIELDS})

        try:
            llm = LLMConfig.model_validate(stored)
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            where = ".".join(str(part) for part in (first.get("loc") or ()))
            message = f"{where}：{first.get('msg', '取值非法')}" if where else str(first.get("msg") or "取值非法")
            return HTTPStatus.UNPROCESSABLE_ENTITY, {"ok": False, "message": f"模型参数不合法 · {message}"}

        api_key = (llm.api_key or "").strip()
        if not api_key:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_API_KEY}
        if not llm.model:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_MODEL}

        probe_fn = getattr(sys.modules.get("stellar.webui.server"), "chat_probe", chat_probe)
        result = (
            probe_fn(llm, api_key, billing=self.billing) if self.billing is not None else probe_fn(llm, api_key)
        )
        _log.info(
            f"profile probe id={target or 'new'} model={llm.model} endpoint={result.get('endpoint')} "
            f"proxy={'on' if result.get('proxy') else 'off'} ok={result.get('ok')} "
            f"status={result.get('status')} ms={result.get('latency_ms')}"
        )
        return HTTPStatus.OK, result
