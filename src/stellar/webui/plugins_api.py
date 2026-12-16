"""控制台插件管理 State Mixin（仅依赖管理器只读快照与同步桥接，不接触插件实现）。"""

from __future__ import annotations

from dataclasses import asdict
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from typing import Any

from stellar.core.logging import get_logger
from stellar.plugins.package import MAX_ZIP_BYTES, PLUGIN_ID_RE

_log = get_logger(stage="webui")
MAX_PLUGIN_BODY_BYTES = MAX_ZIP_BYTES + 1024 * 1024


def _plugin_upload_file(content_type: str, body: bytes) -> tuple[str, bytes]:
    """完整校验单文件 ``multipart/form-data`` 上传体，返回 ``(filename, zip_bytes)``。"""
    if len(body) > MAX_PLUGIN_BODY_BYTES:
        raise ValueError("请求体超过 33 MiB 上限")
    if "\r" in content_type or "\n" in content_type:
        raise ValueError("上传格式无效")
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode() + body
    )
    if message.get_content_type() != "multipart/form-data" or not message.is_multipart() or message.defects:
        raise ValueError("上传格式无效")
    files = [part for part in message.iter_parts() if part.get_filename() is not None]
    if not files:
        raise ValueError("还没选择插件 zip 文件")
    if len(files) != 1:
        raise ValueError("一次只能上传一个插件 zip 包")
    part = files[0]
    if part.is_multipart() or part.defects:
        raise ValueError("上传格式无效")
    filename = str(part.get_filename() or "plugin.zip")
    if not filename.lower().endswith(".zip"):
        raise ValueError("仅支持上传 .zip 插件包")
    payload = part.get_payload(decode=True) or b""
    if not payload:
        raise ValueError("插件压缩包不能为空")
    return filename, payload


class _PluginsStateMixin:
    """插件列表、图标、上传、启停、卸载与 YAML 配置接口。"""

    def plugins_list(self) -> dict[str, Any]:
        manager = getattr(self, "plugins", None)
        if manager is None:
            return {
                "ok": True,
                "available": False,
                "reason": "没有装配这个组件（救援模式，或功能被关闭）",
                "items": [],
                "total": 0,
            }
        try:
            items = [asdict(info) for info in manager.snapshot()]
            return {"ok": True, "available": True, "items": items, "total": len(items)}
        except Exception as exc:
            _log.warning(f"plugins list failed err={type(exc).__name__}: {exc}")
            return {
                "ok": False,
                "available": True,
                "message": f"读取失败：{type(exc).__name__}",
                "items": [],
                "total": 0,
            }

    def plugin_logo(self, plugin_id: str) -> tuple[bytes, str] | None:
        manager = getattr(self, "plugins", None)
        if manager is None or not PLUGIN_ID_RE.fullmatch(plugin_id or ""):
            return None
        path = manager.logo_path(plugin_id)
        if path is None or not path.is_file():
            return None
        try:
            return path.read_bytes(), "image/png"
        except OSError:
            return None

    def plugin_upload(self, content_type: str, body: bytes, *, replace: bool = False) -> tuple[int, dict[str, Any]]:
        manager = getattr(self, "plugins", None)
        if manager is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": "没有装配插件管理器"}
        try:
            filename, raw = _plugin_upload_file(content_type, body)
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": str(exc)}

        res = manager.upload_zip_sync(raw, filename, replace=replace)
        if res.conflict:
            return HTTPStatus.CONFLICT, {
                "ok": False,
                "conflict": True,
                "plugin_id": res.plugin_id,
                "message": res.message,
            }
        if not res.ok:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "plugin_id": res.plugin_id, "message": res.message}
        return HTTPStatus.OK, {
            "ok": True,
            "plugin": asdict(res.plugin) if res.plugin is not None else None,
            "message": res.message,
        }

    def plugin_toggle(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        manager = getattr(self, "plugins", None)
        if manager is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": "没有装配插件管理器"}
        plugin_id = str(payload.get("plugin_id") or "").strip()
        enabled = payload.get("enabled")
        if not PLUGIN_ID_RE.fullmatch(plugin_id) or not isinstance(enabled, bool):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "参数无效"}
        res = manager.toggle_sync(plugin_id, enabled)
        status = HTTPStatus.OK if res.ok else HTTPStatus.BAD_REQUEST
        return status, {
            "ok": res.ok,
            "plugin_id": res.plugin_id,
            "plugin": asdict(res.plugin) if res.plugin is not None else None,
            "message": res.message,
        }

    def plugin_uninstall(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        manager = getattr(self, "plugins", None)
        if manager is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": "没有装配插件管理器"}
        plugin_id = str(payload.get("plugin_id") or "").strip()
        if not PLUGIN_ID_RE.fullmatch(plugin_id):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "非法的 plugin_id"}
        res = manager.uninstall_sync(plugin_id)
        status = HTTPStatus.OK if res.ok else HTTPStatus.BAD_REQUEST
        return status, {"ok": res.ok, "plugin_id": res.plugin_id, "message": res.message}

    def plugin_config_get(self, plugin_id: str) -> tuple[int, dict[str, Any]]:
        manager = getattr(self, "plugins", None)
        if manager is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": "没有装配插件管理器"}
        if not PLUGIN_ID_RE.fullmatch(plugin_id or ""):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "非法的 plugin_id"}
        ok, text, err = manager.read_config_yaml(plugin_id)
        if not ok:
            return HTTPStatus.NOT_FOUND, {"ok": False, "message": err}
        return HTTPStatus.OK, {"ok": True, "plugin_id": plugin_id, "text": text}

    def plugin_config_save(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        manager = getattr(self, "plugins", None)
        if manager is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": "没有装配插件管理器"}
        plugin_id = str(payload.get("plugin_id") or "").strip()
        yaml_text = payload.get("text")
        if not PLUGIN_ID_RE.fullmatch(plugin_id) or not isinstance(yaml_text, str):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "message": "参数无效"}
        res = manager.save_config_sync(plugin_id, yaml_text)
        status = HTTPStatus.OK if res.ok else HTTPStatus.BAD_REQUEST
        return status, {"ok": res.ok, "plugin_id": res.plugin_id, "message": res.message}


__all__ = ["MAX_PLUGIN_BODY_BYTES", "_PluginsStateMixin", "_plugin_upload_file"]
