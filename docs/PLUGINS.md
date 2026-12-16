# 插件

本文是「把上一代 Amiya-Bot 的插件能力接进 Stellar」的方案。三件事：

1. 直接加载上一代的插件包（`pluginsDev` 源码目录、`plugins/*.zip`、控制台上传的 zip）；
2. 控制台新增「插件」页，卡片按插件权重（`priority`）倒序展示，支持上传合法 zip 加载；
3. 收到对话时先问插件，没有插件接手才进入旁听 / Agent 链路。

> 现状：阶段一至阶段四核心架构、控制台管理页与 A/B/C 级兼容层已落地；20 个旧版源码插件的实测加载与兼容情况见 §12。

## 1. 目标与非目标

**目标**

- 旧插件**不改代码**即可加载，至少覆盖不依赖旧宿主服务的插件；依赖旧 `core.*` 宿主服务的插件按兼容层分级接入。
- 插件加载失败只影响该插件：卡片显示失败原因，进程不退出，其余插件与主链路照常工作。
- 插件命中并产出回复后，**不调用 LLM**、不进入 Agent；未命中时行为与现在完全一致。
- 上传与配置遵守现有控制台约束：口令门、`_POST_ROUTES`、体积上限、zip 安全校验、`config.yaml` 单一配置来源。

**非目标**

- 不做进程级沙箱。插件是受信任的 Python 代码，上传权限等同控制台写权限（见 §10）。
- 不兼容旧平台的适配器原生 API（Mirai / CQHttp 事件、旧多账号实例），不迁移旧数据库。
- 不在本方案里做插件商店远端下载依赖；`Requirement` 只做本地已加载集合的校验。

## 2. 现状与约束

### 2.1 上一代插件形态

- 分发单位是 zip：**zip 根**直接是插件文件（`__init__.py`、`main.py`、`README*.md`、`logo.png`、配置 schema / default），`__init__.py` 内容为 `from .main import bot`。
- 源码目录形态等价：`pluginsDev/src/<分类>/<插件>/__init__.py` 导出 `bot`。扫描规则沿用旧 `buildPlugins.py`：遇到含 `__init__.py` 且能导入出 `bot` 的目录即一个插件，其子目录不再单独扫描。
- 插件元数据全在实例属性上：`name` / `version` / `plugin_id` / `plugin_type` / `description` / `document` / `priority`（默认 `1`）。没有独立 manifest。
- 20 个插件里 17 个用旧宿主扩展类 `core.AmiyaBotPluginInstance`，3 个用框架原生 `PluginInstance`。
- 依赖面（源码实际 import 统计）：

| 依赖类别 | 典型导入 | 插件范围 |
|---|---|---|
| 框架消息与构建 | `amiyabot.Message`、`Chain`、`Equal`、`PluginInstance`、`GroupConfig` | 全部 |
| 宿主插件基类 | `core.AmiyaBotPluginInstance`（配置读写、`requirements`、`install/load`） | 17 个 |
| 宿主工具 | `core.util`（`read_yaml`、`create_dir`、`attrdict`、`TimeRecorder` 等） | 多数 |
| 宿主数据库 | `core.database.user/bot/group/messages/plugin`（peewee 模型） | `admin`、`user`、`weibo`、`func`、`skland`、`intellect` 等 |
| 宿主静态数据 | `core.resource.arknightsGameData` | 8 个明日方舟插件 |
| 框架网络/日志 | `amiyabot.network.httpRequests`、`download`、`amiyabot.log.LoggerMa` | 多数 |
| 平台适配器 | `amiyabot.adapters.*`、`@bot.on_event` | `user`、`weibo`、`func` 等少量分支 |

- 注册面（装饰器计数）：`on_message` 65 处、`timed_task` 4、`message_created` 4、`message_before_handle` 3、`on_event` 2、`message_after_send` 2、`message_after_handle` 1。
- 权重语义：`priority` 决定插件安装顺序（降序）；单个处理器的 `on_message(level=...)` 是处理器权重（未指定按 1，越大越优先）；全插件候选里只选**一个**权重最高的处理器执行。

### 2.2 Stellar 的接入点

- 收消息：`gateway.py` 的 `_on_message` 先过触发判定、屏蔽名单，写聊天记录并采样风格/群记忆/表情；`ambient` 进 `AmbientWatcher`，`direct` / `mention` 进 `Pipeline.handle`。
- `Pipeline._dispatch` 的开头依次处理空消息、屏蔽、群静默、内置命令（`/reset`、`/help`、`/style`、`/memory`），随后准备图片，再进入 `SessionGate` + `ConcurrencyLimiter` 跑 Agent。
- 控制台：标准库 HTTP，`_State` 由若干 `StateMixin` 拼成；`server.py` 的 `do_GET` / `do_POST` 按路由分发；前端是 `assets/js/views/*.js` 注册到 `Stellar.views`，导航表在 `app.js` 的 `NAV_GROUPS` / `TITLES`。
- 硬约束（`AGENTS.md`）：框架依赖只在胶水层；跨模块契约只加在 `core/contracts.py`；配置只读 `config.yaml`；异常不进对话；用户可见文案放模块常量区；新增配置同步 `config.yaml.example` 与 `docs/CONFIGURATION.md`；测试地图与文档守门见 `docs/TESTING.md`。

## 3. 总体设计

### 3.1 新增模块与职责

```
src/stellar/plugins/
├── __init__.py
├── manager.py        PluginManager：扫描来源、安装 / 卸载、状态、运行期计数
├── package.py        zip 校验、解压、元数据静态提取、路径规范化
├── registry.py       插件记录（PluginRecord）与权重排序、依赖（Requirement）校验
├── dispatcher.py     纯逻辑：候选匹配、权重选择、结果判定（不碰网络、不碰框架）
├── runtime.py        PluginRuntime：把一次 RequestContext 投给 dispatcher，转换回复并记 trace
└── legacy/           旧插件兼容层（唯一接触旧 API 语义的区域）
    ├── loader.py     插件独立包命名空间（stellar_plugins.<slug>）、按模块 __builtins__.__import__ 拦截、卸载清理
    ├── api.py        PluginInstance / AmiyaBotPluginInstance 复刻、装饰器注册
    ├── message.py    Message 门面与 Chain 复刻，回复导出为 PluginReply
    ├── hooks.py      message_* 钩子、event_bus、timed_task 调度
    ├── config.py     get_config / set_config、默认值与 JSON Schema 校验、落盘
    └── shims/        以 `amiyabot.*` / `core.*` 暴露给旧插件的兼容模块
```

- `plugins/` 是独立一层，只依赖 `core` 契约与 `config`；**不反向 import** `conversation` / `webui` / `integrations`。
- `PluginManager` 持有主 asyncio 事件循环引用，控制台（同步 HTTP 线程）通过主 loop 桥接发起加载、替换与卸载；同时只对装配根和控制台暴露同步只读快照。
- 控制台新增 `webui/plugins_api.py`（`_PluginsStateMixin`），数据来自装配根注入的 `PluginManager`，不 import 插件实现。
- 装配根 `app.py` 创建并持有 `PluginManager` / `PluginRuntime`，传给 `Pipeline` 与控制台。
- 回复发送仍走现有 `ReplyChannel`，插件层只产出 `PluginReply`。

### 3.2 契约（加在 `core/contracts.py`）

```python
PluginState = Literal["loaded", "disabled", "failed", "missing_dependency"]

@dataclass
class PluginInfo:
    """控制台卡片与调度都能读的插件描述（不携带实例本身）。"""
    plugin_id: str
    name: str
    version: str
    priority: int = 1
    plugin_type: str = ""
    description: str = ""
    document: str = ""
    instruction: str = ""
    source: str = ""            # legacy-source / legacy-zip / upload
    path: str = ""
    state: PluginState = "loaded"
    error: str = ""
    handler_count: int = 0
    handled_count: int = 0      # 本次进程启动以来命中次数，仅展示
    legacy: bool = True

@dataclass
class PluginReply:
    text: str = ""
    images: list[str] = field(default_factory=list)   # URL 或本地绝对路径
    at: bool = False
    proactive: bool = False

@dataclass
class PluginDecision:
    matched: bool = False
    replied: bool = False       # 至少发出过一条回复（含 data.send 与 handler 返回值）
    silent: bool = False        # 选中处理器但返回空 / 被钩子拦下：本条到此为止
    failed: bool = False        # 插件异常或超时：记录后按 replied 决定是否继续后续链路
    plugin_id: str = ""
    handler: str = ""
    replies: list[PluginReply] = field(default_factory=list)
    elapsed_ms: int = 0
```

- `PluginDispatcher` Protocol 只暴露 `async def dispatch(self, ctx: RequestContext, trigger: str, *, send: Callable[[PluginReply], Awaitable[None]] | None = None) -> PluginDecision`；`Pipeline` 统一依赖它，测试用假实现即可离线覆盖。
- 若单次 handler 先通过 `data.send(...)` 发出过部分回复，随后才抛异常或超时，则记 `failed=True` 且保留 `replied=True`，调用方不再回退 Agent（避免同一句话被答两次）。
- `RequestContext` 新增 `raw_text: str = ""` 字段，保留去前缀、拼引用块和占位词替换前的原始用户正文，供插件匹配与 `Message.text_original` 使用。

### 3.3 运行期目录

全部放在 `data/plugins/`（已在 `.gitignore`，Docker 由现有 `stellar-data` 卷持久化）：

```
data/plugins/
├── packages/          上传的 zip（按 <plugin_id>-<version>.zip 落盘）
├── extracted/         上传 zip 解压后的工作副本（<plugin_id>/）
├── config/            插件配置（<plugin_id>.yaml，按旧插件 global_config_default 初始化）
└── state/             兼容层附属状态（旧数据库等按插件隔离）
```

源码目录来源（如 `../Amiya-Bot/pluginsDev/src`）**原地只读加载**，不复制、不写脏。

### 3.4 配置段

`config.yaml` 新增 `plugins` 段（全局配置，不支持按群覆盖）：

| 字段 | 默认 | 说明 |
|---|---|---|
| `enabled` | `true` | 关闭后不加载、不分发，控制台页面显示不可用 |
| `allow_unmentioned` | `true` | 允许不要求 `@` 的插件处理器（`check_prefix=False` 或自定义 `verify`）在 `ambient.enabled=false` 时依然响应群消息 |
| `dirs` | `[]` | 额外来源：旧插件源码根（如 `../Amiya-Bot/pluginsDev/src`，也接受 `pluginsDev` 自动落到其 `src/`）或旧 zip 目录（如 `../Amiya-Bot/plugins`） |
| `store_dir` | `data/plugins` | 上传包、解压副本、配置与状态的根目录 |
| `handler_timeout_s` | `20` | 单个插件处理器超时；超时按失败处理 |

- 字段定义只写在 `config/models.py`（`Field(description=...)`），`webui/schema.py` 加对应段声明，同步 `config.yaml.example` 与 `docs/CONFIGURATION.md`。
- 修改 `enabled` / `dirs` 需重启生效；上传新插件立即加载，不写 `config.yaml`。
- 校验：`store_dir` 不能指向仓库源码目录；`dirs` 不存在或不可读只告警不阻止启动。

## 4. 插件加载

### 4.1 来源与发现

启动时按顺序扫描：

1. `plugins.dirs` 中的每一项：
   - 若目录内有 `src/` 子目录（传的是 `pluginsDev` 根），取 `src/` 作为源码根；
   - 源码根递归查找插件目录：同时有 `__init__.py` 且导入后暴露 `bot` 的目录算一个插件，其子目录跳过；
   - 若目录中是 `*.zip`，逐个按 zip 安装处理。
2. `plugins.store_dir/packages/*.zip`：上传过的插件包，重启后自动重新加载。
3. 同一 `plugin_id` 冲突：先扫到的生效，后扫到的记为失败（`duplicate plugin_id`），卡片两个条目都可见、后一个标失败原因。

### 4.2 zip 合法性校验（`package.py`）

上传和扫描外置 zip 走同一套**两阶段校验**，不合法直接拒绝并给出原因：

| 检查 | 规则 |
|---|---|
| 结构 | 根目录必须有 `__init__.py`；允许包一层同名顶层目录，自动规范化去掉；否则「不是合法插件包」 |
| 路径 | 拒绝绝对路径、`..`、盘符、符号链接、加密条目、重复条目 |
| 规模 | 压缩包 ≤ 32 MiB；解压后总大小 ≤ 128 MiB；条目数 ≤ 1000；单文件 ≤ 32 MiB（超限视为 zip 炸弹） |
| 文件类型 | 拒绝 `__pycache__`、`*.pyc`、`*.so`、`*.pyd`、`*.dll`、`*.exe`、隐藏文件；其余按原样保留（插件可带 json/yaml/md/png 资源） |
| 入口 | `plugin_id` 匹配 `[a-z0-9][a-z0-9_-]{0,63}`（同时用作目录名），并具备 `name` / `version` |

两阶段执行顺序：

1. **静态预检（零代码执行）**：完成结构、路径、规模、文件类型校验并解压到临时目录后，先用 `ast` 静态扫描 `__init__.py` / `main.py` 提取字面量 `plugin_id` 与 `version`。若命中已存在的 `plugin_id` 且请求未带 `?replace=1`，**直接返回 409 并清理临时目录，不执行新包任何代码**。
2. **动态导入确认**：确认不冲突或已带 `?replace=1` 后，再桥接到主事件循环通过 `LegacyPluginLoader` 隔离导入 `__init__.py`，校验 `bot` 实例及 `plugin_id` / `name` / `version` 并执行生命周期，成功后原子移动到 `store_dir/extracted/<plugin_id>/`。极少数插件若 `plugin_id` 为动态表达式导致静态提取不到，导入拿到 `plugin_id` 后再做冲突检查，冲突时立即卸载回滚并返回 409。

任何一步失败清理临时目录、保留原有同 id 插件。

### 4.3 元数据与生命周期

- 元数据不要求插件作者新增 manifest：加载期导入 `bot` 后直接读取实例属性，`document` / `instruction` 若传的是文件路径则读取内容（与旧宿主一致），`logo.png` 找包内文件，控制台通过 `/api/plugins/logo/<plugin_id>` 读取。
- 线程与并发约束：所有插件的导入、`install()`、`load()`、`uninstall()` 与 `timed_task` 启停均在主 asyncio 事件循环内受同一把 `asyncio.Lock` 保护执行（控制台上传线程通过 `asyncio.run_coroutine_threadsafe` 桥接），确保插件内 `asyncio.create_task()` 可用且热替换无并发竞态。
- 生命周期沿用旧顺序：按 `priority` 降序调用 `install()`（同步）→ 全部装完后调用 `load()`（同步；异步工作由插件自己 `create_task`）→ 运行期定时任务启动；卸载时先停定时任务、退订事件、调用 `uninstall()`。
- 热替换顺序：先停止旧插件定时任务 → 新版本导入并 `install()` / `load()` 成功后原子替换注册表快照 → 再调用旧实例 `uninstall()` 并清理旧模块；在飞 handler 持有旧对象引用自然结束（受 `handler_timeout_s` 兜底）。若新版本任一步失败，恢复旧插件定时任务并保留旧版。
- `Requirement` 只在已加载集合里做版本字面量比对；缺失依赖 → 该插件状态 `missing_dependency`，不安装、不加载，卡片写明缺谁，不联网补拉。
- 插件 `install()` / 导入抛异常：记 `logger(stage="plugin")`，状态 `failed`，继续加载下一个。

### 4.4 失败隔离与状态

`PluginManager` 只保留成功加载的插件参与分发；失败 / 禁用 / 缺依赖的插件只出现在卡片里。任何插件异常都不向上抛，不允许把插件错误变成群消息（延续「异常不进对话」）。

## 5. 旧插件兼容层

### 5.1 兼容面分级

| 级 | 内容 | 对应插件 | 阶段 |
|---|---|---|---|
| A. 消息与配置 | `PluginInstance` / `AmiyaBotPluginInstance`、`on_message`（keywords / `Equal` / 正则 / verify / level / group_id / check_prefix / allow_direct / direct_only）、`Message`、`Chain`、`get_config` / `set_config`、`install/load/uninstall`、`logo` / 文档 | `talking`、`ai/chat` 等轻量插件 | 阶段二 |
| B. 钩子与调度 | `message_created` / `message_before_handle` / `message_after_handle` / `message_after_send`、`event_bus`、`timed_task`（`each` / `cron`）、`core.util` 常用函数、`amiyabot.network` 薄封装 | `func`、`admin`、`replace` 等 | 阶段二 / 三 |
| C. 宿主数据服务 | `core.database.*`（按插件隔离的 SQLite，表结构由插件自己定义）、`core.resource.arknightsGameData` 静态数据接口、`core.lib.baiduCloud` | `user`、`arknights/*`、`skland`、`weibo` | 阶段三 |
| D. 不兼容（显式报错） | `amiyabot.adapters.*` 具体平台实例、`@bot.on_event` 平台事件、旧多账号 `core.bot`、`Message.wait` / `Message.wait_channel` 多轮阻塞等待（会卡死 `SessionGate` 导致同会话后续消息死锁）、浏览器网页截图（`Chain.html` 降级） | 相关插件的少部分分支（调用 `wait` 等不兼容方法时显式抛不支持异常并记日志/trace） | 记录为已知限制，不做 |

兼容层只复刻旧 API 的**语义**，不复制旧宿主代码，也不 import 旧项目的 `core` 包。缺失的 `core.*` 子模块在导入期就抛出明确的 `ModuleNotFoundError`，卡片展示「缺少兼容模块 core.xxx」而不是运行时静默失败。

### 5.2 映射到 Stellar 契约

| 旧插件视角 | 兼容层实现 |
|---|---|
| `bot = PluginInstance(...)` / `AmiyaBotPluginInstance(...)` | `legacy/api.py` 中的同名类，保留构造签名与属性；装饰器只是把处理器 / 钩子登记到注册表，不启动任何框架服务 |
| `@bot.on_message(...)` | 转成 `HandlerSpec(verify/keywords/level/group_id/check_prefix/allow_direct/direct_only)`，匹配逻辑纯函数化，供 `dispatcher.py` 离线测试 |
| `verify(data)` 返回 `(bool, weight, keypoint)` | 在 `Message` 门面上挂 `data.verify`（`result` / `weight` / `keypoint`），与原语义一致 |
| `Message` | `legacy/message.py` 的轻量门面，从 `RequestContext` 与 `raw` 填字段：`text_original` 取 `ctx.raw_text`、`text` 取去前缀文本（跳过 `PLACEHOLDER_TEXTS` 占位文本）、`user_id`、`nickname`、`channel_id`、`guild_id`、`is_direct`、`is_admin`、`is_at`、`is_self`、`message_id`、`image_list` 等；`await data.send(chain)` 通过 `PluginRuntime` 注入的发送回调实时经 `ReplyChannel` 发出并记录进 `decision.replies`，handler 最终返回值追加为最后一条 |
| `Chain(data).text(...).image(...).at(...)` | 转换为 `PluginReply`；`str` 返回值按纯文本回复处理；`html()` 降级为「文本 + 链接」 |
| `bot.get_config(key, channel_id=None)` / `set_config` | 读 `data/plugins/config/<plugin_id>.yaml`（以 `global_config_default` 与 `global_config_schema` 校验，缺省降级到默认值、不抛异常）；按群配置沿用旧行为，仅在提供 `channel_config_default` 时生效 |
| `bot.install()` / `uninstall()` / `load()` | 由 `PluginManager` 按优先级顺序调用；同步方法不 `await` |
| `message_created` 等钩子 | 兼容层在 dispatch 的各时点调用：`created` 可改写门面字段；`before_handle` 返回 `False` 阻断本条（`silent`）；`after_handle` 在回复后调用；`after_send` 由通道发送后回调 |
| `timed_task(each=..., trigger='cron', ...)` | 兼容层自带轻量调度器（asyncio 任务，随 `PluginManager` 启停；cron 用 croniter 或等价实现，不引入新依赖的前提下用标准库轮询实现） |
| `event_bus` | 兼容层进程内同步总线，仅插件间通信用 |
| `amiyabot.log.LoggerMa` | 适配到 `core/logging.get_logger(stage="plugin", plugin=...)` |
| `amiyabot.network.httpRequests` / `download` | 薄封装到标准库/现有 HTTP 客户端，保留函数名与返回形状 |
| `core.database.*` | 兼容 shim：每插件独立 SQLite 文件 `data/plugins/state/<id>/legacy.db`，在 shim 内部懒导入 peewee（未安装时仅相关 C 级插件报缺失依赖，不进核心层、不影响离线测试）；不共享 Stellar 自身状态 |
| `core.resource.arknightsGameData` | 阶段三：由旧 `arknightsGameData` 插件发布的数据实例适配为同名静态类；数据缺失时相关插件失败并写明原因 |

**本地图片**：旧插件常返回本地图片路径（抽卡、表情等）。现有 `src/stellar/integrations/qq/channel.py` 已支持 `Chain.image(target=...)` 发送本地图（由框架直传媒体），因此**阶段二直接在通道发送侧分流即可**——`AmiyaBotReplyChannel.send` 与 `InteractionReplyResponder.send_interaction` 遍历 `images` 时，对 `http://` / `https://` 走 `chain.image(url=...)`，对其余存在且合法的本地文件路径走 `chain.image(target=...)`，同样经过 `ChatLogChannel` 抄写，无需另建上传协议。

### 5.3 加载隔离

- 每个插件及其子模块全部加载在 `stellar_plugins.<slug>.*` 独立包命名空间下，**不修改全局 `sys.path`**（插件内的相对导入及同目录顶层裸名导入由自定义 `LegacyPluginLoader` 定向解析到该插件命名空间），避免 20 个插件同名文件（`main.py` 等）互相串扰及多线程竞争。
- 通过为每个插件模块注入定制 `__builtins__.__import__`，仅把该模块及其函数体内的 `amiyabot` / `amiyabot.*`、`core` / `core.*` 导入重定向到 `stellar.plugins.legacy.shims.*`，**完全不篡改全局 `sys.modules["amiyabot"]` 与 `sys.modules["core"]`**。
- 这样可以同时满足四件事：1）不干扰 Stellar 胶水层启动时绑定的真实 `amiyabot`；2）控制台线程热上传与主事件循环并发安全；3）插件 handler 内部运行期的延迟 `import` 仍稳定命中 shim；4）`tests/test_isolation.py` 的 `FRAMEWORK_FILE_SUFFIXES` **保持不变（不放宽白名单）**，运行时守卫检查 `sys.modules` 也不出现真实 `amiyabot`。
- 插件纯逻辑模块（`plugins.dispatcher` / `plugins.registry` 等）加入 `CORE_MODULES`，确保无 `amiyabot` 环境可离线导入测试。
- 卸载 / 重载时清理 `sys.modules` 中该 `stellar_plugins.<slug>` 前缀的模块，避免残留旧代码。

## 6. 消息优先触发

### 6.1 链路位置

```
QQ 消息 / 交互
  ▼
gateway：触发判定 / 屏蔽 / 熔断 / 聊天记录
  ├─ 交互按钮点击（ctx.raw 为 InteractionReplyResponder）─► Pipeline._dispatch（跳过插件，直进 Agent）
  ├─ direct / mention ─► Pipeline._dispatch
  │                        ├─ 空消息 / 屏蔽 / 静默
  │                        ├─ 内置命令（/reset /help /style /memory）  ← 宿主保留，插件不截胡
  │                        ├─ ★ 插件分发（SessionGate 内，图片准备之前）
  │                        │     ├─ replied → 经 ReplyChannel 发送，结束
  │                        │     ├─ silent  → 结束（不调 Agent）
  │                        │     ├─ failed 且未发过回复 → 记日志/trace，继续
  │                        │     ├─ failed 且已部分发送 → 记日志/trace，结束（不再回退 Agent）
  │                        │     └─ no_match → 继续
  │                        ├─ 图片准备 → SessionGate/Limiter → Agent（原链路不变）
  └─ ambient ─► Pipeline.try_plugin_ambient(ctx)（SessionGate 内，复用群静默 / Journal / ReplyChannel）
                  ├─ replied / silent / failed(已部分发送) → 结束，不进旁听
                  └─ no_match / failed(未发送) → 若开旁听则进旁听缓冲，否则结束
```

- **统一收口到 `Pipeline`**：`ambient` 不在 `gateway.py` 另起分发链路，而是走 `Pipeline.try_plugin_ambient(ctx) -> bool`，复用 `SessionGate`、`GroupControl` 群静默检查、`ReplyJournal`（`MODE_PLUGIN`）、`ctx.reply_record_id`、多账号 `ReplyChannel` 与异常抑制；仅命中或实际处理异常时记一条 journal，普通 `no_match` 直接返回 `False`，不写无意义 `skip` 记录。
- **跳过按钮点击**：`gateway.py` 中按钮点击构造的 `RequestContext`（`ctx.raw` 为 `InteractionReplyResponder`）直接跳过插件分发，避免截胡 Agent 生成的按钮选项，也防止门面误读非 `Message` 对象。
- 插件分发放在图片准备之前：命中的插件不必等图片下载，也不触发视觉模型前置处理。
- 只持 `SessionGate`（同会话串行，保证插件状态与用户交互顺序），不占 `ConcurrencyLimiter` 的 LLM 槽位；单处理器由 `handler_timeout_s` 兜底。
- `ambient` 的插件分发只让 `check_prefix=False` 或 `verify` 命中、且 `allow_direct` 规则允许的处理器参与（旧框架里这类处理器本来就不要求 @）；默认 `check_prefix=True` 的处理器只响应 `mention` / `direct`。旁听评估不会对插件已回复的消息再开一次 Agent。

### 6.2 候选与权重规则

1. **匹配**：对每个已加载插件的每个处理器做匹配（`verify` 优先，`keywords` 规则同旧框架：字符串、字符串列表、`re.compile`、`Equal`；`check_prefix` 控制是否需要 @/前缀；`direct_only` / `allow_direct` 控制私聊）。文本匹配使用 `ctx.raw_text`（原始用户正文，不含 `Pipeline` 拼上的引用块），对 `PLACEHOLDER_TEXTS`（纯 @、纯语音占位等）不做关键词文本匹配。`verify` 是异步函数，返回 `bool` 或 `(bool, weight, keypoint)`，异常按 `failed` 处理、不持续阻塞。
2. **排序**：候选按 `weight` 降序；`weight` 相同按 **插件 `priority` 降序**；再相同按插件加载顺序。全局只选**一个**候选执行（与旧框架一致，避免两个插件同时答）。
3. **`group_id`**：同一 `group_id` 由插件配置统一开关（与旧 `func` 插件的功能开关语义一致），不改变「全局只选一个」。
4. **规则纯函数化**：`dispatcher.py` 接收 `list[HandlerEntry]` + 消息快照，返回选中项，不依赖 asyncio 以外的东西；异步 `verify` 在 `runtime.py` 里包一层超时。

### 6.3 结果与异常

| 结果 | 行为 |
|---|---|
| 选中处理器产出 `Chain` / `str` / `PluginReply`（非空） | 实时（`data.send`）与收尾（返回值）均转成 `PluginReply`，经 `ReplyChannel.send` 发出；记 `stage="plugin"` 事件与记录模式 `plugin`；结束本条 |
| 选中处理器返回 `None` / 空（且未发过 `data.send`） | `silent`：不回任何话、不进 Agent（与旧框架一致）；记 trace |
| 处理器抛异常 / 超时（未发出任何回复） | `failed`：只记日志与回复记录（`error` 字段，`stage="plugin"`），**不向群里发兜底句**；继续走 Agent / 旁听原流程 |
| 处理器抛异常 / 超时（已通过 `data.send` 发出部分回复） | `failed` + `replied=True`：只记日志与回复记录，**不向群里发兜底句，也不再回退 Agent**（避免双重回复） |
| 没有任何候选 | `no_match`：走原流程，无任何行为变化 |

- 内置命令优先级高于插件：`/reset` 等必须由宿主处理，不能被插件同名关键词抢走。
- 插件回复同样经过现有 `ChatLogChannel` 抄进聊天记录；回复记录摘要里新增 `plugin` 信息（`plugin_id` / `handler` / `elapsed_ms`），`journal.py` 的 `MODE_*` 增加 `MODE_PLUGIN = "plugin"`，`trace` 的 `stage` 增加 `plugin`。
- 若 `ChatLogChannel` 在通道层抄写，插件回复与 Agent 回复路径一致，无需额外处理。

### 6.4 旁听边界

- 无 @ 插件触发与 AI 旁听开关解耦：当 `plugins.enabled=true` 且 `plugins.allow_unmentioned=true`（且已加载插件存在不要求前缀的处理器）时，即使 `ambient.enabled=false`，非 @ 群消息仍到达网关并只执行 `Pipeline.try_plugin_ambient(ctx)`；未命中则直接丢弃，不入旁听缓冲也不触发 AI 旁听。
- 当 `plugins.allow_unmentioned=false` 且 `ambient.enabled=false` 时，非 @ 群消息在 `classify` 阶段即判 `ignore`，保持「只回被点名」的既有语义。
- 群处于 `GroupControl` 静默期时，`try_plugin_ambient` 同样被静默拦下，不响应无 @ 插件；只有被点名（`mention` / `direct`）才按原规则自动解除静默。
- 插件回复不进群风格 / 群记忆采样（采样仍在网关完成，与插件无关）。

## 7. 控制台「插件」页

### 7.1 页面

- 左侧导航「管理」组新增一项：`插件`，图标用拼图/扩展块；`TITLES` 同步加 `plugins: "插件"`，hash 路由 `#/plugins`。
- 内容区：顶部工具条（`立即刷新`、主按钮 `添加插件`），下方卡片网格（响应式，一列起、宽屏 3–4 列）。
- **卡片**（只展示已加载插件 + 失败/缺失依赖卡，按 `priority` 倒序，同权重按名称）：
  - 图标（`logo.png`，没有则首字母占位）
  - 名称 + 版本（`name v1.0`）
  - 权重徽标：`权重 {priority}`（显眼位置，解释为「数值越大越先」）
  - 类型徽标（`official` / `custom` / 空）
  - 简介（`description`，最多两行省略）
  - 底部信息：`plugin_id`、来源（源码目录 / 上传包 / 内置扫描）、处理器数、本次启动命中次数
  - 状态：`已加载` / `失败` / `缺依赖` / `已禁用`；失败态用红色并在卡片内展示 `error` 摘要
- 点击卡片打开详情弹窗：完整文档（`document` / `instruction`）、来源路径、错误全文、YAML 独立配置编辑与上传包卸载（`source == "upload"`）。卡片右上角支持单插件启用/禁用（持久化在 `data/plugins/state.json`）。

### 7.2 接口

| 方法与路径 | 作用 | 说明 |
|---|---|---|
| `GET /api/plugins` | 列表 | `{ok, available, items, total}`；`items` 已按权重排序，字段即 `PluginInfo` 的 JSON 形态；`available=false` 时 `reason` 说明未装配原因（救援模式等） |
| `GET /api/plugins/logo/<plugin_id>` | 卡片图标 | 找不到返回 404；只读 `store_dir` / 插件目录内文件，不接任意路径 |
| `GET /api/plugins/config/<plugin_id>` | 读取配置 YAML | 读取 `data/plugins/config/<plugin_id>.yaml` 原文，防路径穿越 |
| `POST /api/plugins/upload` | 上传并加载 zip | `multipart/form-data`，字段 `file`；支持 `?replace=1` 表示确认替换同 `plugin_id`；加入 `_POST_ROUTES` |
| `POST /api/plugins/toggle` | 启停插件 | `{plugin_id, enabled}`；持久化到 `data/plugins/state.json` 并热卸载/重载 |
| `POST /api/plugins/uninstall` | 卸载上传包 | 仅支持 `source == "upload"`；清理 `packages/` 与 `extracted/<id>/` |
| `POST /api/plugins/config` | 保存配置 YAML | 校验 YAML 映射后写盘 `data/plugins/config/<plugin_id>.yaml` 并原地刷新实例内存 |

- 上传请求体上限单独定义 `MAX_PLUGIN_BODY_BYTES`（32 MiB + multipart 余量），沿用 `stickers_api._sticker_uploads` 的 multipart 完整校验方式；非 multipart / 多文件 / 超限返回 400/413。
- 线程边界：HTTP 线程仅做 multipart 读取、zip 静态校验与 AST 409 预检；实际导入、生命周期执行与热替换通过 `PluginManager` 桥接到主 asyncio 事件循环加锁执行；救援模式（`PluginManager` 未装配）返回 `404`/`503` 与明确原因。
- 响应：成功 `{ok: true, plugin: {...}}`；校验失败 `{ok: false, message: "原因"}`；同 id 已存在且未带 `replace` 返回 409 + `plugin_id`，前端弹确认后重传。
- 上传成功后只影响运行期内存与 `data/plugins/`，**不写 `config.yaml`**；重复上传同 id 先装新版本，失败保留旧版本继续运行。
- 所有接口沿用既有口令门与 `_POST_ROUTES` 出站/写操作约束；`GET /api/plugins` 不返回凭据（旧插件配置里可能有 key，详情只返回文档，不返回配置值）。

### 7.3 前端实现

- 新增 `assets/js/views/plugins.js`，沿用 `S.views.plugins = {...}` 注册与 Naive UI 组件；在 `index.html` 引入 `<script defer src="/assets/js/views/plugins.js"></script>`。
- 上传：隐藏 `<input type="file" accept=".zip">`，`添加插件` 按钮触发；`FormData.append("file", file)` 提交；上传中按钮 loading + 禁用重复提交；成功 `S.toast("插件已加载", "success")` 并刷新列表；失败 toast 错误原因（截断到一句话）。
- 加载/刷新失败显示页内错误条与重试按钮，不白屏；救援模式下显示「插件未装配」占位。
- 卡片权重徽标与网格样式写进 `console.css`，遵守现有深浅主题变量，不新增固定颜色。
- 不轮询（插件状态变化低频），保留手动刷新；列表返回后本地只做渲染，不在前端重排（排序以服务端为准）。

### 7.4 配置页与部署

- `webui/schema.py` 增加 `PLUGINS` 段（字段来自 `config/models.py` 的 `PluginsConfig`，说明文字取自 `Field(description=...)`）；`test_config.py` / `test_webui.py` 的字段覆盖守卫一并更新。
- `config.yaml.example` 增加 `plugins` 段示例（`dirs` 示例写 `../Amiya-Bot/pluginsDev/src` 这样的相对路径，并注明相对工作目录）。
- Docker：上传内容已在 `data/plugins`，现有 `stellar-data` 卷即可持久化；文档说明源码目录来源需要挂载进容器（或改为上传 zip）。

## 8. 测试与验收

### 8.1 新增用例

| 用例文件 | 锁住什么 |
|---|---|
| `tests/test_plugin_package.py` | zip 校验：缺 `__init__.py`、路径穿越、符号链接、超限、非法 `plugin_id`、包一层目录规范化、AST 静态预检 409 时不执行新包顶层代码、合法包可导入并读出元数据；原子替换失败保留旧版本 |
| `tests/test_plugin_manager.py` | 来源扫描（源码目录 + zip 目录 + 上传目录）、同 id 冲突、`priority` 降序、依赖缺失状态、`install/load/uninstall` 顺序、跨线程桥接主 loop 加载/热替换与并发安全、失败插件不影响其他插件 |
| `tests/test_plugin_dispatch.py` | 匹配规则（keywords / `Equal` / 正则 / `verify` / `check_prefix` / `allow_direct`）、权重排序（level 优先、同 level 插件 priority 优先、同权重加载顺序）、引用块不污染匹配、占位词不误触发、全局只选一个、`silent` / `failed` / `no_match` 分流、异常不回群 |
| `tests/test_plugin_pipeline.py` | 用假 `PluginDispatcher` 走 `Pipeline`：命中不调 LLM、不写会话记忆；未命中走 Agent；内置命令先于插件；按钮交互（`InteractionReplyResponder`）跳过插件；群静默期拦无 @ 插件；部分 `data.send` 后异常不双重回复；`ambient.enabled=false` 且 `allow_unmentioned=true` 时无 @ 插件可用且不触发旁听；`trace` / 记录模式正确 |
| `tests/test_plugin_legacy.py` | 加载夹具插件（复刻 `talking` 的 `verify` + `get_config`、`Chain` 文本/图片、钩子）：handler 运行期延迟 `import amiyabot`/`core` 命中 shim、多段 `await data.send()`、`data.wait()` 显式报错、本地图片走 `Chain.image(target=...)`、`on_message` 返回 keypoint、`get_config` 降级、`message_before_handle` 阻断、缺失 `core.*` 模块的报错卡片 |
| `tests/test_webui.py`（补充） | `GET /api/plugins` 排序与字段、`POST /api/plugins/upload` 鉴权/大小/失败/成功/替换确认、logo 路由防路径穿越 |
| `tests/test_webui_assets.py`（现有守卫自动覆盖） | 新视图模板不出现单反斜杠转义 |
| `tests/test_isolation.py`（更新） | `FRAMEWORK_FILE_SUFFIXES` 白名单保持不变；仅在 `CORE_MODULES` 加入插件纯逻辑模块，且运行时 `sys.modules` 不出现 `amiyabot` |

`docs/TESTING.md` 的「改动前先看」表同步登记新增用例，否则 `test_doc_hygiene.py` 会拦。

### 8.2 验收清单

- [ ] `config.yaml` 填入旧项目 `pluginsDev/src` 与 `plugins` 目录后启动：能加载的插件出现在「插件」页，卡片按 `priority` 倒序；加载失败的显示原因，进程不退出。
- [ ] 上传一个旧格式 zip（如 `amiyabot-talking-1.8.zip`）：校验通过、落盘 `data/plugins/`、立即出现在卡片里；重启后仍加载。
- [ ] 上传非法 zip（改后缀的文本、路径穿越、缺 `__init__.py`、超大包）：返回明确错误，不产生残留文件。
- [ ] 群里发插件关键词（如 `talking` 配置的问答）：插件先于 Agent 回复，回复记录里是 `plugin` 模式且没有 LLM 调用；发未命中关键词的消息仍由 Agent 回答。
- [ ] 插件处理器抛异常：群里不出现兜底句，日志与回复记录里有 `plugin` 阶段错误，Agent 正常接管。
- [ ] `.venv/bin/python -m pytest -q` 与 `.venv/bin/ruff check src tests` 全绿。

## 9. 实施阶段

**阶段一：契约、配置与加载器**

- `core/contracts.py` 加契约；`config/models.py` 加 `PluginsConfig` 与 schema；`plugins/package.py` + `manager.py` + `registry.py`。
- 先支持原生形态与旧格式的导入骨架（只读元数据、无法执行的旧插件标 `failed` 并给出缺模块原因）。
- 验收：`test_plugin_package.py` / `test_plugin_manager.py` 通过；无插件时主链路零变化。

**阶段二：兼容层 A/B 级 + 消息分发**

- `legacy/api.py`、`message.py`、`config.py`、`hooks.py`、必要 shim；`dispatcher.py` + `runtime.py`，接入 `Pipeline` 统一分发（含 `try_plugin_ambient`）、`PluginManager` 跨线程主 loop 桥接，以及 `AmiyaBotReplyChannel` / `InteractionReplyResponder` 本地图片分流（`url=` vs `target=`）。
- 覆盖 `talking` 与 `calculator` 这类轻依赖插件作为样板；`pluginsDev/src/talking` 直接加载可用。
- 验收：`test_plugin_dispatch.py` / `test_plugin_pipeline.py` / `test_plugin_legacy.py` 通过；`talking` 关键词在离线假通道下能回复。

**阶段三：控制台与上传**

- `webui/plugins_api.py`、`server.py` 路由、`plugins.js` 视图、导航与样式、`config.yaml.example`、文档。
- 验收：上传 / 列表 / 排序 / 失败卡片 / logo / `test_webui.py` 通过；`stellar` 启动后手工冒烟页面。

**阶段四：兼容层 C 级与剩余插件**

- `core.database.*` SQLite shim、`core.util` 补全、`core.resource.arknightsGameData` 适配、`amiyabot.network` 封装、定时任务与 `event_bus` 收尾。
- 逐个加载 `pluginsDev/src` 下 20 个插件，产出实际兼容表（每个插件：可加载 / 缺哪个 shim / 不兼容原因），追加到本文件；无法兼容的写清原因，不硬做。
- 验收：能加载的插件在控制台卡片中状态正确；依赖旧平台事件的分支明确标注为不支持。

## 10. 风险与取舍

| 风险 / 取舍 | 处理 |
|---|---|
| 旧插件依赖 `core.*` 宿主面很大，不可能 100% 兼容 | 分级兼容（§5.1）；缺模块在加载期明确报错并显示在卡片，不拖垮进程；阶段四按实际插件逐个补，兼容表随文档维护 |
| 旧插件是任意 Python 代码，加载即执行 | 不做沙箱，信任模型等同「能进控制台的人」；靠口令门 + 上传校验（路径/体积/类型）挡住误操作与 zip 炸弹；文档明示不要上传不可信来源的插件 |
| 兼容层替换 `amiyabot` / `core` 模块名可能影响 Stellar 自身或运行期延迟 import | 采用自定义 `LegacyPluginLoader` + per-module `__builtins__.__import__` 拦截，不改全局 `sys.modules`/`sys.path`，`test_isolation.py` 白名单保持不变；插件若直接调用 `importlib.import_module("core...")` 属已知边界 |
| 控制台同步线程热上传与主事件循环存在并发竞态 | `PluginManager` 持有主 loop 引用，上传线程通过 `run_coroutine_threadsafe` 在主 loop 单把 `asyncio.Lock` 下完成加载、生命周期执行与注册表快照原子替换 |
| 409 替换确认前直接 `import` 会执行未确认新包代码 | 预检用 `ast` 静态提取字面量 `plugin_id`，命中即在零代码执行下返回 409；仅极少数动态生成 `plugin_id` 的包在导入后回滚并返 409 |
| `Message.wait` / `wait_channel` 多轮等待会阻塞 `SessionGate` | 同一会话后续消息等待同一把会话锁会造成死锁，明确划入 D 级不支持，调用时直接抛不支持异常并记日志/trace |
| 旧插件本地图片发送能力 | 复用现有 `Chain.image(target=...)`，阶段二即在发送通道按 `url=` / `target=` 分流支持本地图，并同步进 `ChatLogChannel` |
| `get_config` 的旧配置数据不随插件包迁移 | 上传/加载时用 `global_config_default` 初始化 `data/plugins/config/<id>.yaml`；旧项目 `resource/plugins/` 的配置不自动导入，需要时在文档给出拷贝指引 |
| 插件优先级与处理器权重容易混 | 文档与卡片只叫 `priority` 为「权重（插件级）」，`level` 为「处理器优先级」；排序规则在 §6.2 写死并由用例锁定 |
| 同 `plugin_id` 重复上传造成旧版被覆盖 | 默认 409 需确认替换；先加载新版本成功再替换旧版，失败保留旧版；包文件按 `id-version.zip` 保留便于回滚 |

## 11. 需要同步的文档

- `docs/ARCHITECTURE.md`：模块树加入 `plugins/`，§分层表与「一次群消息的处理」补插件分发分支，核心契约表补新 Protocol。
- `docs/BEHAVIOR.md`：新增「插件优先」小节（匹配、权重、静默/失败语义、内置命令与旁听的边界）。
- `docs/CONFIGURATION.md`：`plugins` 段全字段、控制台前端「插件」页规则。
- `docs/OPERATIONS.md`：控制台「插件」页使用说明、上传限制、源码目录加载与 Docker 注意事项。
- `docs/TESTING.md`：登记新增用例及其守门目标。
- `config.yaml.example`：`plugins` 段示例与默认值。
- `README.md`：功能列表补「插件（兼容上一代插件包）」。

## 12. 旧插件实测兼容表（20 个插件目录）

在临时工作目录离线加载 `../Amiya-Bot/pluginsDev/src` 的实测结果（父目录识别为插件后已剪枝跳过 `arknightsGameData/builder`）：

| 插件目录 | `plugin_id` | 实测状态 | 说明 / 缺项原因 |
|---|---|---|---|
| `talking` | `amiyabot-talking` | `loaded` | 完全兼容（`verify` + `get_config` + 本地图片 + `Chain.html` 降级） |
| `arknights/calculator` | `amiyabot-arknights-calculator` | `loaded` | 关键词与正则分支直接可用；无参 `data.wait` 显式报错 |
| `admin` | `amiyabot-admin` | `loaded` | 完全兼容（`core.database.bot/group` SQLite shim + `TimeRecorder`） |
| `ai/blm` | `amiyabot-blm-library` | `loaded` | 完全兼容（`threadPool` + `core.database.plugin` + `httpRequests`） |
| `arknights/stage` | `amiyabot-arknights-stages` | `missing_dependency` | 依赖 `amiyabot-arknights-gamedata` |
| `arknights/enemy` | `amiyabot-arknights-enemy` | `missing_dependency` | 依赖 `amiyabot-arknights-gamedata` |
| `arknights/material` | `amiyabot-arknights-material` | `missing_dependency` | 依赖 `amiyabot-arknights-gamedata` |
| `arknights/arknightsGameData` | — | `failed` | 缺宿主模块 `core.GitAutomation`（未提供远端 git 自动同步） |
| `ai/chat` | — | `failed` | 缺宿主模块 `core.bot` |
| `arknights/gacha` | — | `failed` | 缺宿主模块 `core.resource.remote_config` |
| `arknights/intellect` | — | `failed` | 缺旧平台适配器 `amiyabot.adapters.tencent.qqGroup`（D 级不支持） |
| `game/guess` | — | `failed` | 缺旧平台适配器 `amiyabot.adapters.tencent.qqGroup`（D 级不支持） |
| `func` | — | `failed` | 缺旧平台适配器 `amiyabot.adapters.tencent.qqGuild`（D 级不支持） |
| `skland` | — | `failed` | 缺旧平台适配器 `amiyabot.adapters.tencent.qqGuild`（D 级不支持） |
| `arknights/operatorArchives` | — | `failed` | 缺旧平台适配器 `amiyabot.adapters.mirai`（D 级不支持） |
| `user` | — | `failed` | 缺旧平台适配器 `amiyabot.adapters.mirai`（D 级不支持） |
| `arknights/recruit` | — | `failed` | 缺旧平台适配器 `amiyabot.adapters.cqhttp`（D 级不支持） |
| `game/wordle2` | — | `failed` | 缺阻塞交互模块 `amiyabot.builtin.message.waitEvent`（D 级不支持） |
| `weibo` | — | `failed` | 缺框架工厂 `amiyabot.factory.BotHandlerFactory`（D 级不支持） |
| `replace` | — | `failed` | 缺未捆绑第三方依赖 `requests_html` |
