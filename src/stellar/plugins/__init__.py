"""插件子系统：包校验、注册表、管理器与旧插件隔离加载。"""

from stellar.plugins.manager import PluginManager, UploadResult
from stellar.plugins.package import (
    MAX_EXTRACTED_BYTES,
    MAX_SINGLE_FILE_BYTES,
    MAX_ZIP_BYTES,
    MAX_ZIP_ENTRIES,
    PLUGIN_ID_RE,
    PackageError,
    PackagePrecheck,
    precheck_plugin_dir,
    validate_and_extract_zip,
)
from stellar.plugins.registry import PluginRecord, PluginRegistry, compare_versions
from stellar.plugins.runtime import PluginRuntime

__all__ = [
    "MAX_EXTRACTED_BYTES",
    "MAX_SINGLE_FILE_BYTES",
    "MAX_ZIP_BYTES",
    "MAX_ZIP_ENTRIES",
    "PLUGIN_ID_RE",
    "PackageError",
    "PackagePrecheck",
    "PluginManager",
    "PluginRecord",
    "PluginRegistry",
    "PluginRuntime",
    "UploadResult",
    "compare_versions",
    "precheck_plugin_dir",
    "validate_and_extract_zip",
]
