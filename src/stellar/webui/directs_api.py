"""控制台单聊管理（用户目录、私聊覆盖、聊天记录、会话与配额）State Mixin。"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from pydantic import ValidationError

from stellar.config import (
    GroupConfigConflictError,
    GroupConfigError,
    ProfilesSection,
    fold_profiles,
)
from stellar.config.directusers import DirectRegistryError
from stellar.config.models import (
    DEFAULT_PRESET_ID,
    DEFAULT_PRESET_NAME,
    LLM_ROLES,
    DirectConfig,
    overridable_fields,
    overridable_sections,
)
from stellar.core.logging import get_logger
from stellar.webui.groups_api import _behavior_from_raw
from stellar.webui.schema import describe_direct_fields, describe_direct_sections

_log = get_logger(stage="webui")
_MISSING_USER = "缺少用户标识"
_REGISTRY_UNAVAILABLE = "私聊用户目录未就绪（救援模式）"
_CONFIG_UNAVAILABLE = "私聊配置未就绪（救援模式或没装配私聊配置存储）"
_CHATLOG_UNAVAILABLE = "聊天记录未就绪（救援模式）"
_QUOTA_UNAVAILABLE = "配额记录未就绪（救援模式）"
_ACCESS_INVALID = "access 只能是 default / allow / block"
_UNBIND_FAILED = "解除模型绑定失败，未删除"


def _direct_from_raw(raw: dict[str, Any]) -> DirectConfig:
    """从配置原文读 ``direct`` 段；坏值退回默认。"""
    block = raw.get("direct")
    try:
        return DirectConfig.model_validate(block if isinstance(block, dict) else {})
    except ValidationError:
        return DirectConfig()


def _folded_profiles(raw: dict[str, Any]) -> tuple[dict[str, Any], ProfilesSection]:
    folded = fold_profiles(raw.get("profiles"), raw.get("llm"))
    try:
        section = ProfilesSection.model_validate(folded)
    except ValidationError:
        section = ProfilesSection()
    return folded, section


def _preset_rows(folded: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for entry in folded.get("role_presets") or []:
        if not isinstance(entry, dict):
            continue
        preset_id = str(entry.get("id") or "").strip()
        if not preset_id:
            continue
        name = str(entry.get("name") or "").strip() or (
            DEFAULT_PRESET_NAME if preset_id == DEFAULT_PRESET_ID else preset_id
        )
        rows.append({"id": preset_id, "name": name})
    return rows


def _downgrade_view(value: Any) -> dict[str, Any]:
    block = value if isinstance(value, dict) else {}
    raw_turns = block.get("max_turns", 0)
    try:
        max_turns = max(0, int(raw_turns or 0))
    except (TypeError, ValueError):
        max_turns = 0
    return {
        "enabled": bool(block.get("enabled", False)),
        "model": str(block.get("model") or "").strip(),
        "max_turns": max_turns,
        "window": str(block.get("window") or "daily").strip() or "daily",
    }


def _direct_overridable_dump(behavior: Any) -> dict[str, dict[str, Any]]:
    """按私聊可覆盖边界裁剪每段配置，和群聊的值物化口径一致。"""
    tts_provider = behavior.tts.provider
    dumped: dict[str, dict[str, Any]] = {}
    for sec in overridable_sections("direct"):
        fields = overridable_fields(sec, scope="direct", tts_provider=tts_provider)
        if not fields:
            continue
        sec_dump = getattr(behavior, sec).model_dump()
        dumped[sec] = {key: sec_dump[key] for key in fields if key in sec_dump}
    return dumped


def _meta_dict(entry: Any, user_id: str) -> dict[str, Any]:
    if entry is None:
        return {
            "user_id": user_id,
            "account_id": "",
            "alias": "",
            "nickname": "",
            "access": "default",
            "first_seen_at": 0.0,
            "last_seen_at": 0.0,
            "updated_at": 0.0,
            "display_name": user_id,
        }
    if isinstance(entry, dict):
        data = dict(entry)
    elif callable(getattr(entry, "to_dict", None)):
        data = dict(entry.to_dict())
    else:
        data = {
            "user_id": getattr(entry, "user_id", user_id),
            "account_id": getattr(entry, "account_id", ""),
            "alias": getattr(entry, "alias", ""),
            "nickname": getattr(entry, "nickname", ""),
            "access": getattr(entry, "access", "default"),
            "first_seen_at": getattr(entry, "first_seen_at", 0.0),
            "last_seen_at": getattr(entry, "last_seen_at", 0.0),
            "updated_at": getattr(entry, "updated_at", 0.0),
        }
    user = str(data.get("user_id") or data.get("user") or user_id)
    alias = str(data.get("alias") or "").strip()
    nickname = str(data.get("nickname") or "").strip()
    access = str(data.get("access") or "default").strip() or "default"
    if access not in ("default", "allow", "block"):
        access = "default"
    data.update(
        {
            "user_id": user,
            "alias": alias,
            "nickname": nickname,
            "access": access,
            "display_name": str(data.get("display_name") or alias or nickname or user),
        }
    )
    return data


def _as_meta_map(registry: Any) -> dict[str, Any]:
    entries: dict[str, Any] = {}
    if registry is None:
        return entries
    snapshot = getattr(registry, "snapshot", None)
    if callable(snapshot):
        try:
            raw = snapshot()
            if isinstance(raw, dict):
                for user, entry in raw.items():
                    key = str(user or "").strip()
                    if key:
                        entries[key] = entry
        except Exception as exc:
            _log.debug(f"direct registry snapshot failed err={type(exc).__name__}: {exc}")
    list_users = getattr(registry, "list_users", None)
    if callable(list_users):
        try:
            raw_list = list_users()
        except Exception as exc:
            _log.debug(f"direct registry list failed err={type(exc).__name__}: {exc}")
            raw_list = []
        for entry in raw_list or []:
            if isinstance(entry, str):
                key = entry.strip()
            elif isinstance(entry, dict):
                key = str(entry.get("user_id") or entry.get("user") or "").strip()
            else:
                key = str(getattr(entry, "user_id", "") or "").strip()
            if key and key not in entries:
                entries[key] = entry
    return entries


class _DirectsStateMixin:
    """单聊用户列表、详情、私聊配置覆盖、聊天记录、会话重置与删除方法集。"""

    def _direct_store(self) -> Any:
        store = getattr(self, "direct_config", None)
        if store is None:
            store = getattr(self, "_direct_config", None)
        return store

    def _direct_registry_obj(self) -> Any:
        registry = getattr(self, "direct_registry", None)
        if registry is None:
            registry = getattr(self, "_direct_registry", None)
        return registry

    def _default_account(self) -> str:
        fn = getattr(self, "_default_account_id", None)
        if callable(fn):
            return fn()
        accounts_fn = getattr(self, "_accounts_view", None)
        accounts = accounts_fn() if callable(accounts_fn) else []
        return accounts[0]["id"] if accounts else ""

    def _accounts_list(self) -> list[dict[str, Any]]:
        fn = getattr(self, "_accounts_view", None)
        return fn() if callable(fn) else []

    def _direct_account(self, user_id: str) -> str:
        """这个用户属于哪个账号：目录归属 → 聊天记录 → 默认账号。"""
        registry = self._direct_registry_obj()
        if registry is not None:
            owner_fn = getattr(registry, "account_of", None)
            if callable(owner_fn):
                try:
                    owner = str(owner_fn(user_id) or "").strip()
                except Exception:
                    owner = ""
                if owner:
                    return owner
        local: dict[str, str] = getattr(self, "_direct_account_local", None) or {}
        if local.get(user_id):
            return local[user_id]
        chatlog = getattr(self, "chatlog", None)
        if chatlog is not None:
            fn = getattr(chatlog, "account_of", None)
            if callable(fn):
                try:
                    owner = str(fn(user_id, channel="direct") or "").strip()
                except TypeError:
                    owner = str(fn(user_id) or "").strip()
                except Exception:
                    owner = ""
                if owner:
                    return owner
        return self._default_account()

    def _direct_overrides(self, user_id: str) -> dict[str, dict[str, Any]]:
        store = self._direct_store()
        if store is None:
            return {}
        fn = getattr(store, "override_sections", None)
        if not callable(fn):
            return {}
        try:
            data = fn(user_id)
        except Exception as exc:
            _log.debug(f"direct overrides failed err={type(exc).__name__}: {exc}")
            return {}
        return data if isinstance(data, dict) else {}

    def _direct_messages(self, user_id: str) -> int:
        chatlog = getattr(self, "chatlog", None)
        if chatlog is None:
            return 0
        fn = getattr(chatlog, "count", None)
        if not callable(fn):
            return 0
        try:
            return int(fn(user_id, channel="direct") or 0)
        except TypeError:
            try:
                return int(fn(user_id) or 0)
            except Exception:
                return 0
        except Exception:
            return 0

    def _direct_session_state(self, user_id: str) -> dict[str, Any] | None:
        memory = getattr(self, "memory", None)
        if memory is None:
            return None
        fn = getattr(memory, "inspect", None)
        if not callable(fn):
            return None
        try:
            data = fn(f"direct:{user_id}")
        except Exception as exc:
            _log.debug(f"direct session inspect failed err={type(exc).__name__}: {exc}")
            return None
        return data if isinstance(data, dict) else None

    def _direct_turn_count(self, user_id: str) -> int:
        data = self._direct_session_state(user_id)
        if not isinstance(data, dict):
            return 0
        try:
            return int(data.get("turn_count") or 0)
        except (TypeError, ValueError):
            return 0

    def _clear_direct_session_state(self, user_id: str) -> None:
        key = f"direct:{user_id}"
        memory = getattr(self, "memory", None)
        if memory is not None:
            fn = getattr(memory, "clear", None)
            if not callable(fn):
                fn = getattr(memory, "reset", None)
            if callable(fn):
                try:
                    fn(key)
                except Exception as exc:
                    _log.debug(f"direct memory clear failed err={type(exc).__name__}: {exc}")
        tickets = getattr(self, "tickets", None)
        if tickets is not None:
            fn = getattr(tickets, "clear", None)
            if not callable(fn):
                fn = getattr(tickets, "drop", None)
            if callable(fn):
                try:
                    fn(key)
                except Exception as exc:
                    _log.debug(f"direct tickets clear failed err={type(exc).__name__}: {exc}")

    def _direct_quota(self, user_id: str) -> dict[str, Any]:
        fn = getattr(self, "_quota_status_for", None)
        if not callable(fn):
            return {}
        try:
            data = fn("direct", user_id)
        except Exception as exc:
            _log.debug(f"direct quota status failed err={type(exc).__name__}: {exc}")
            return {}
        return data if isinstance(data, dict) else {}

    def _direct_default_name(self, rows: list[dict[str, str]], configured: str) -> tuple[str, str]:
        names = {row["id"]: row["name"] for row in rows}
        effective = configured if configured and configured in names else DEFAULT_PRESET_ID
        if effective not in names and rows:
            effective = rows[0]["id"]
        label = names.get(effective) or (DEFAULT_PRESET_NAME if effective == DEFAULT_PRESET_ID else effective)
        return effective, label

    def _direct_preset_names(
        self, rows: list[dict[str, str]], bindings: dict[str, str], default_id: str
    ) -> tuple[dict[str, str], str]:
        names = {row["id"]: row["name"] for row in rows}
        resolved: dict[str, str] = {}
        for user, preset_id in bindings.items():
            target = preset_id if preset_id in names else default_id
            resolved[user] = names.get(target) or (
                DEFAULT_PRESET_NAME if target == DEFAULT_PRESET_ID else target
            )
        return resolved, names.get(default_id) or (
            DEFAULT_PRESET_NAME if default_id == DEFAULT_PRESET_ID else default_id
        )

    def _direct_bindings(self, folded: dict[str, Any]) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        for entry in folded.get("direct_bindings") or []:
            if not isinstance(entry, dict):
                continue
            user = str(entry.get("user") or "").strip()
            if not user:
                continue
            result.append({"user": user, "preset": str(entry.get("preset") or "").strip()})
        return result

    def directs_view(self, account: str = "") -> dict[str, Any]:
        """单聊管理页：用户列表 + 私聊配置 + 角色预设 + 默认值。"""
        accounts = self._accounts_list()
        selected_account = str(account or "").strip() or (accounts[0]["id"] if accounts else "")
        raw, _err = self._read_parsed()
        folded, _section = _folded_profiles(raw)
        rows = _preset_rows(folded)
        configured_default = str(folded.get("direct_default_preset") or "").strip()
        default_id, _default_name = self._direct_default_name(rows, configured_default)
        bindings_list = self._direct_bindings(folded)
        binding_map = {item["user"]: item["preset"] for item in bindings_list}
        resolved_names, _ = self._direct_preset_names(rows, binding_map, default_id)

        registry = self._direct_registry_obj()
        meta_map = _as_meta_map(registry)
        ids: set[str] = set(meta_map)

        store = self._direct_store()
        if store is not None:
            list_fn = getattr(store, "list_users", None)
            if callable(list_fn):
                try:
                    stored_users = list_fn()
                except Exception as exc:
                    _log.debug(f"direct config users failed err={type(exc).__name__}: {exc}")
                    stored_users = []
            else:
                groups_fn = getattr(store, "groups", None)
                stored_users = groups_fn() if callable(groups_fn) else []
            if isinstance(stored_users, dict):
                stored_users = list(stored_users)
            for value in stored_users or []:
                user = str(value or "").strip()
                if user:
                    ids.add(user)

        ids.update(binding_map)

        chatlog = getattr(self, "chatlog", None)
        if chatlog is not None:
            directs_fn = getattr(chatlog, "directs", None)
            try:
                if callable(directs_fn):
                    raw_directs = directs_fn(account=selected_account or None)
                else:
                    groups_fn = getattr(chatlog, "groups", None)
                    raw_directs = (
                        groups_fn(account=selected_account or None, channel="direct")
                        if callable(groups_fn)
                        else []
                    )
                ids.update(str(item).strip() for item in raw_directs or [] if str(item).strip())
            except TypeError:
                try:
                    fallback = directs_fn() if callable(directs_fn) else []
                    ids.update(str(item).strip() for item in fallback if str(item).strip())
                except Exception as exc:
                    _log.debug(f"direct chatlog users failed err={type(exc).__name__}: {exc}")
            except Exception as exc:
                _log.debug(f"direct chatlog users failed err={type(exc).__name__}: {exc}")

        memory = getattr(self, "memory", None)
        if memory is not None:
            direct_keys_fn = getattr(memory, "direct_keys", None)
            if callable(direct_keys_fn):
                try:
                    keys = direct_keys_fn()
                except Exception as exc:
                    _log.debug(f"direct memory keys failed err={type(exc).__name__}: {exc}")
                    keys = []
            else:
                keys_fn = getattr(memory, "keys", None)
                try:
                    keys = keys_fn() if callable(keys_fn) else []
                except Exception as exc:
                    _log.debug(f"direct memory keys failed err={type(exc).__name__}: {exc}")
                    keys = []
            for key in keys or []:
                text = str(key or "")
                if not text.startswith("direct:"):
                    continue
                user = text.split(":", 1)[1].strip()
                if user:
                    ids.add(user)

        users: list[dict[str, Any]] = []
        for user_id in ids:
            entry = meta_map.get(user_id)
            meta = _meta_dict(entry, user_id)
            owner = self._direct_account(user_id) or str(meta.get("account_id") or "") or self._default_account()
            if selected_account and accounts and owner != selected_account:
                continue
            overrides = self._direct_overrides(user_id)
            override_count = sum(
                len(fields) for fields in overrides.values() if isinstance(fields, dict)
            )
            users.append(
                {
                    "id": user_id,
                    "alias": meta["alias"],
                    "nickname": meta["nickname"],
                    "display_name": meta["display_name"],
                    "access": meta["access"],
                    "account": owner,
                    "first_seen_at": meta.get("first_seen_at", 0.0),
                    "last_seen_at": meta.get("last_seen_at", 0.0),
                    "messages": self._direct_messages(user_id),
                    "preset": binding_map.get(user_id, ""),
                    "preset_name": resolved_names.get(
                        user_id,
                        rows[0]["name"] if rows else DEFAULT_PRESET_NAME,
                    ),
                    "override_count": override_count,
                    "turn_count": self._direct_turn_count(user_id),
                    "quota": self._direct_quota(user_id),
                }
            )
        users.sort(
            key=lambda item: (
                -float(item.get("last_seen_at") or 0.0),
                -int(item.get("messages") or 0),
                str(item["id"]),
            )
        )

        behavior = _behavior_from_raw(raw)
        direct_cfg = _direct_from_raw(raw)
        return {
            "ok": True,
            "users": users,
            "accounts": accounts,
            "account": selected_account,
            "presets": rows,
            "direct_default_preset": configured_default,
            "direct_bindings": bindings_list,
            "default_preset_id": DEFAULT_PRESET_ID,
            "direct": {
                "values": {
                    "enabled": direct_cfg.enabled,
                    "access_mode": direct_cfg.access_mode,
                    "record_chat": direct_cfg.record_chat,
                },
                "fields": describe_direct_fields(),
            },
            "sections": describe_direct_sections(tts_provider=behavior.tts.provider),
            "editable": store is not None,
        }

    def direct_detail(self, user_id: str, account: str = "") -> tuple[int, dict[str, Any]]:
        """单个私聊用户：目录信息 + 模型绑定 + 私聊覆盖 + 会话与配额。"""
        target = str(user_id or "").strip()
        if not target:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_USER}
        raw, _err = self._read_parsed()
        folded, section = _folded_profiles(raw)
        rows = _preset_rows(folded)
        configured_default = str(folded.get("direct_default_preset") or "").strip()
        default_id, _default_name = self._direct_default_name(rows, configured_default)
        bindings = {item["user"]: item["preset"] for item in self._direct_bindings(folded)}
        preset_id = bindings.get(target, "")
        resolved_names, _ = self._direct_preset_names(rows, {target: preset_id}, default_id)

        registry = self._direct_registry_obj()
        entry = None
        if registry is not None:
            get_fn = getattr(registry, "get", None)
            if callable(get_fn):
                try:
                    entry = get_fn(target)
                except Exception:
                    entry = None
        if entry is None:
            entry = _as_meta_map(registry).get(target)
        meta = _meta_dict(entry, target)
        account_hint = str(account or "").strip() or self._direct_account(target)

        store = self._direct_store()
        version = 0
        if store is not None:
            version_fn = getattr(store, "version_of", None)
            if callable(version_fn):
                try:
                    version = int(version_fn(target) or 0)
                except Exception:
                    version = 0
        section_overrides = self._direct_overrides(target)
        behavior = _behavior_from_raw(raw)
        effective_behavior = behavior
        if store is not None:
            resolve_fn = getattr(store, "resolve", None)
            if callable(resolve_fn):
                try:
                    effective_behavior = resolve_fn(target)
                except Exception:
                    effective_behavior = behavior

        effective_preset = section.effective_preset("direct", target)
        effective_info: dict[str, Any] = {}
        if effective_preset is not None:
            effective_info = {
                "id": effective_preset.id,
                "name": effective_preset.name
                or (DEFAULT_PRESET_NAME if effective_preset.id == DEFAULT_PRESET_ID else effective_preset.id),
                "builtin": effective_preset.id == DEFAULT_PRESET_ID,
                "roles": {role: effective_preset.roles.get(role) for role in LLM_ROLES},
                "downgrade": _downgrade_view(effective_preset.downgrade.model_dump()),
            }

        return HTTPStatus.OK, {
            "ok": True,
            "user": target,
            "account": account_hint,
            "meta": meta,
            "preset": preset_id,
            "preset_name": resolved_names.get(
                target,
                rows[0]["name"] if rows else DEFAULT_PRESET_NAME,
            ),
            "presets": rows,
            "direct_default_preset": configured_default,
            "effective_preset_info": effective_info,
            "version": version,
            "section_overrides": section_overrides,
            "global_sections": _direct_overridable_dump(behavior),
            "effective_sections": _direct_overridable_dump(effective_behavior),
            "direct_sections": describe_direct_sections(tts_provider=behavior.tts.provider),
            "session": self._direct_session_state(target),
            "quota": self._direct_quota(target),
            "editable": store is not None,
        }

    def save_direct_meta(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """保存目录元信息：备注、访问档位与所属账号。"""
        target = str(payload.get("user") or payload.get("user_id") or "").strip()
        if not target:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_USER}
        registry = self._direct_registry_obj()
        if registry is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": _REGISTRY_UNAVAILABLE}
        access = payload.get("access")
        if access is not None:
            access = str(access).strip()
            if access not in ("default", "allow", "block"):
                return HTTPStatus.UNPROCESSABLE_ENTITY, {"ok": False, "message": _ACCESS_INVALID}
        kwargs: dict[str, Any] = {}
        if "alias" in payload:
            kwargs["alias"] = payload.get("alias")
        if access is not None:
            kwargs["access"] = access
        if "account" in payload:
            kwargs["account_id"] = str(payload.get("account") or "").strip()
        try:
            entry = registry.set_meta(target, **kwargs)
        except DirectRegistryError as exc:
            return HTTPStatus.UNPROCESSABLE_ENTITY, {"ok": False, "message": str(exc)}
        except OSError as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": f"写盘失败：{exc}"}
        account = str(payload.get("account") or "").strip()
        _log.info(f"direct meta saved user={target[:8]}… access={_meta_dict(entry, target).get('access')}")
        return HTTPStatus.OK, {
            "ok": True,
            "user": target,
            "meta": _meta_dict(entry, target),
            "view": self.directs_view(account),
        }

    def save_direct_config(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """按段写入/删除某个私聊用户的配置覆盖，支持乐观锁版本冲突检测。"""
        store = self._direct_store()
        if store is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": _CONFIG_UNAVAILABLE}
        target = str(payload.get("user") or payload.get("user_id") or "").strip()
        if not target:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_USER}

        set_sections = payload.get("set")
        if set_sections is None:
            set_sections = {}
        if not isinstance(set_sections, dict):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "set 应当是分段字段表"}

        delete_fields = payload.get("delete")
        if delete_fields is None:
            delete_fields = {}
        if not isinstance(delete_fields, dict):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "delete 应当是分段字段列表"}

        version = payload.get("version")
        if version is not None and (not isinstance(version, int) or isinstance(version, bool)):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "version 应当是整数"}

        try:
            patch_fn = getattr(store, "patch_user", None)
            if callable(patch_fn):
                override = patch_fn(
                    target,
                    set_sections=set_sections,
                    delete_fields=delete_fields,
                    expected_version=version,
                )
            else:
                override = store.patch_group(
                    target,
                    set_sections=set_sections,
                    delete_fields=delete_fields,
                    expected_version=version,
                )
        except GroupConfigConflictError as exc:
            return HTTPStatus.CONFLICT, {
                "ok": False,
                "code": "conflict",
                "expected_version": exc.expected,
                "actual_version": exc.actual,
                "message": str(exc),
            }
        except GroupConfigError as exc:
            return HTTPStatus.UNPROCESSABLE_ENTITY, {"ok": False, "message": str(exc)}
        except OSError as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": f"写盘失败：{exc}"}

        sections = override.sections if isinstance(getattr(override, "sections", None), dict) else {}
        ambient = override.ambient if isinstance(getattr(override, "ambient", None), dict) else {}
        new_version = int(getattr(override, "version", 0) or 0)
        total = sum(len(fields) for fields in sections.values())
        account = str(payload.get("account") or "").strip()
        _log.info(f"direct config saved user={target[:8]}… fields={total} version={new_version}")
        return HTTPStatus.OK, {
            "ok": True,
            "user": target,
            "account": account or self._direct_account(target),
            "version": new_version,
            "section_overrides": sections,
            "overrides": ambient,
            "view": self.directs_view(account),
        }

    def direct_chat(
        self,
        user_id: str,
        account: str = "",
        limit: int = 80,
        before: int | None = None,
        after: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """某个私聊用户的聊天记录（旧→新）。"""
        target = str(user_id or "").strip()
        if not target:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_USER, "messages": [], "total": 0}
        log = getattr(self, "chatlog", None)
        if log is None:
            return HTTPStatus.OK, {
                "ok": True,
                "enabled": False,
                "user": target,
                "messages": [],
                "total": 0,
                "has_more": False,
            }
        try:
            size = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            size = 80
        try:
            before_seq = max(0, int(before or 0))
            after_seq = max(0, int(after or 0))
        except (TypeError, ValueError):
            before_seq = 0
            after_seq = 0
        messages, has_more = log.history(
            target,
            limit=size,
            before=before_seq,
            after=after_seq,
            account=account,
            channel="direct",
        )
        try:
            total = int(log.count(target, channel="direct") or 0)
        except Exception:
            total = 0
        return HTTPStatus.OK, {
            "ok": True,
            "enabled": bool(getattr(log, "enabled", True)),
            "user": target,
            "account": account or self._direct_account(target),
            "messages": messages,
            "total": total,
            "has_more": has_more,
        }

    def clear_direct_chat(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """清空某个私聊用户的聊天记录（只清内存视图；归档随轮转淘汰）。"""
        target = str(payload.get("user") or payload.get("user_id") or "").strip()
        if not target:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_USER}
        log = getattr(self, "chatlog", None)
        if log is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": _CHATLOG_UNAVAILABLE}
        removed = int(log.clear(target, channel="direct") or 0)
        _log.info(f"direct chat cleared user={target[:8]}… count={removed}")
        return HTTPStatus.OK, {"ok": True, "user": target, "removed": removed}

    def direct_session(self, user_id: str) -> dict[str, Any]:
        """查看某个私聊用户的会话记忆（不刷新活跃时间）。"""
        target = str(user_id or "").strip()
        if not target:
            return {"ok": False, "message": _MISSING_USER, "available": False, "session": None}
        memory = getattr(self, "memory", None)
        return {
            "ok": True,
            "available": memory is not None,
            "user": target,
            "session": self._direct_session_state(target),
        }

    def reset_direct_session(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """清空某个私聊用户的会话记忆与按钮票据。"""
        target = str(payload.get("user") or payload.get("user_id") or "").strip()
        if not target:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_USER}
        self._clear_direct_session_state(target)
        _log.info(f"direct session reset user={target[:8]}…")
        return HTTPStatus.OK, {
            "ok": True,
            "user": target,
            "cleared": True,
            "session": self._direct_session_state(target),
        }

    def delete_direct(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """从单聊管理里删掉一个用户：解绑角色预设、清覆盖/会话/聊天/配额与目录。"""
        target = str(payload.get("user") or payload.get("user_id") or "").strip()
        if not target:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": _MISSING_USER}

        raw, _err = self._read_parsed()
        folded, _section = _folded_profiles(raw)
        bindings = self._direct_bindings(folded)
        unbound = False
        if any(item["user"] == target for item in bindings):
            next_bindings = [item for item in bindings if item["user"] != target]
            status, body = self.save_profiles({"direct_bindings": next_bindings})
            if status != HTTPStatus.OK or not body.get("ok"):
                return status, {
                    "ok": False,
                    "message": body.get("message") or _UNBIND_FAILED,
                    "issues": body.get("issues") or [],
                }
            unbound = True

        store = self._direct_store()
        cleared_overrides = False
        if store is not None:
            clear_fn = getattr(store, "clear", None)
            if callable(clear_fn):
                try:
                    cleared_overrides = bool(clear_fn(target))
                except OSError as exc:
                    return HTTPStatus.INTERNAL_SERVER_ERROR, {
                        "ok": False,
                        "message": f"删私聊覆盖失败：{exc}",
                    }

        self._clear_direct_session_state(target)

        chat_cleared = 0
        chatlog = getattr(self, "chatlog", None)
        if chatlog is not None:
            try:
                chat_cleared = int(chatlog.clear(target, channel="direct") or 0)
            except Exception as exc:
                _log.debug(f"direct chat clear failed err={type(exc).__name__}: {exc}")

        quota_reset = 0
        quota = getattr(self, "quota", None)
        reset_fn = getattr(quota, "reset", None) if quota is not None else None
        if callable(reset_fn):
            try:
                quota_reset = int(reset_fn("direct", target) or 0)
            except Exception as exc:
                _log.debug(f"direct quota reset failed err={type(exc).__name__}: {exc}")

        removed_meta = False
        registry = self._direct_registry_obj()
        if registry is not None:
            delete_fn = getattr(registry, "delete", None)
            if callable(delete_fn):
                try:
                    removed_meta = bool(delete_fn(target))
                except Exception as exc:
                    _log.debug(f"direct registry delete failed err={type(exc).__name__}: {exc}")

        account = str(payload.get("account") or "").strip()
        _log.info(
            f"direct deleted user={target[:8]}… unbound={unbound} overrides={cleared_overrides} "
            f"chat={chat_cleared} quota={quota_reset} meta={removed_meta}"
        )
        return HTTPStatus.OK, {
            "ok": True,
            "user": target,
            "account": account,
            "unbound": unbound,
            "cleared_overrides": cleared_overrides,
            "cleared_chat": chat_cleared,
            "cleared_session": True,
            "quota_reset": quota_reset,
            "removed_meta": removed_meta,
            "view": self.directs_view(account),
        }


__all__ = ["_DirectsStateMixin"]
