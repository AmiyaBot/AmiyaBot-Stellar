# 模型预设与角色预设

一句话：`profiles.items` 只是**参数**，`role_presets` 说「谁用哪套参数」，`bindings` /
`direct_bindings` 说「哪个群 / 哪个私聊用户用哪套预设」。

## 结构

```
profiles.items[]               平级模型列表：provider / model / key / 温度 / 思考档位（各自带 key）
        │
        └── role_presets[].roles
              ├── chat            对话（群聊与单聊都可见；可被绑定替换）
              └── join_prefilter  接话前判断「要不要开口」（仅群聊；单聊清空并跳过）
        role_presets[].downgrade   当天轮数达到阈值后的降级模型

stickers.learn_profile         表情包打标：全局唯一，不进角色预设、不跟会话换
video.profile                  视频理解：全局唯一，留空则沿用当前会话模型

profiles.group_default_preset  群聊默认角色预设（留空 = default）
profiles.direct_default_preset 单聊默认角色预设（留空 = default）
profiles.bindings[]            群 → 一套角色预设
profiles.direct_bindings[]     私聊用户 → 一套角色预设
role_presets[id=default]       默认角色预设：不可删除、id 固定，所有路由的锚点
```

一个模型预设可以被多套角色预设引用；装配时只给「被默认角色预设、类型默认或绑定引用到」
的模型（含降级模型）建客户端，没被引用的不占连接池。

## 为什么分两层

- **模型参数**和**谁用它**是两件会分别变化的事。同一个 Gemini 端点，对话和预筛可能都想用，
  也可能只有一个想用；混在一张表里，复制三次参数就漂了。
- **一套角色预设**表达的是「这个群 / 这个私聊的模型搭配」，例如「Gemini 对话 + DeepSeek 预筛」。
  群 / 单聊绑定必须是预设：只绑模型的话，「说话用贵的、判断用便宜的」就表达不出来。
- 对话要语气和判断力，值得用好模型；预筛只输出「接 / 不接」，便宜模型就够。
- 表情包打标是**全局唯一的业务配置**（`stickers.learn_profile`）：它跟的是「表情包」这个功能，
  不跟会话走，也不该被某套预设顺手换掉。
- 默认角色预设是**结构性锚点**：没有「顶层默认模型」这个隐式回退，未绑定会话、后台兜底与
  配置校验都落到 `id: default` 的预设上，所以它必须存在且不可删除。

## 配置

```yaml
profiles:
  items:
    - id: "cheap"
      name: "便宜"
      llm:
        provider: openai
        base_url: "https://api.deepseek.com/v1"
        api_key: "sk-..."
        model: "deepseek-flash"
    - id: "chat"
      name: "对话"
      llm:
        provider: gemini
        api_key: "sk-..."
        model: "gemini-3.8-flash"
  role_presets:
    - id: default
      name: "默认角色预设"
      roles:
        chat: "chat"
        join_prefilter: "cheap"
      downgrade:
        enabled: false
        model: ""
        max_turns: 0
        window: daily
    - id: "main"
      name: "Gemini 对话 + DeepSeek 预筛"
      roles:
        chat: "chat"
        join_prefilter: "cheap"
      downgrade:
        enabled: true
        model: "cheap"
        max_turns: 50
        window: daily
  group_default_preset: ""
  direct_default_preset: ""
  bindings:
    - group: "B1A2C3D4..."
      preset: "main"
  direct_bindings:
    - user: "USER_OPENID..."
      preset: "main"
```

规则：

- 预设里的值是**模型预设 id**，写不存在的 id 启动直接报错，不静默退回。
- 角色留空 = 沿用默认角色预设里对应角色的模型。
- 绑定只替换该会话的 `chat` 与降级配置；`join_prefilter` 只对群聊生效，单聊解析时会被清空。
- 路由顺序：群聊 `bindings` → `group_default_preset` → `default`；单聊 `direct_bindings` →
  `direct_default_preset` → `default`；其他渠道走 `default`。
- 每个模型预设各自维护 `api_key`（必填）；`base_url` 不继承，留空按自己的 `provider` 取默认端点。
- 降级：`enabled` 打开、`model` 非空且 `max_turns > 0` 时生效；启用但未填 `model` 时沿用默认
  角色预设的降级模型。当天轮数达到阈值后，候选链切换为「降级模型 → 默认预设降级模型 →
  默认预设 `chat`」；未超限时为「生效 `chat` → 默认预设 `chat` → 已启用时的降级模型」。
  当天计数按 `(渠道, 会话标识)` 存 `data/chat-quota.json`，跨天（UTC+8）清零。
- 群记忆例外：`groupkb.use_group_model`（默认 `true`）让归纳与长期整合优先走该群绑定的
  `chat` 路由（未绑定群走默认角色预设的 `chat`），失败逐档回落；关掉后固定用默认角色预设。
- 表情包打标与视频理解不进角色预设：分别固定读 `stickers.learn_profile` 与 `video.profile`。
- 旧写法读入时自动折叠：缺少 `default` 角色预设时，顶层 `llm` 段折成一套模型预设（`legacy_default`，
  名为「默认模型」，已有 `items` 也保留），顶层 `llm.api_key` 会补到 `api_key` 留空的条目；`default` / `roles` 合成
  「原有配置」预设，旧 `bindings[].profiles` 链只取第一档并折成只含 `chat` 的预设；缺少
  `default` 时自动补齐。在控制台保存一次即写回新结构。

## 控制台

三个页面，职责不重叠：

- **模型配置**：平级模型列表（新建 / 编辑 / 测试连接 / 删除）+ 角色配置预设（角色与超量降级）。
  `id: default` 的预设标记「默认 · 不可删除」，只能编辑内容。
- **群聊管理**：顶部「所有群 · 默认」选群聊默认预设与全局接话参数，左侧列表选群，右侧改该群的
  预设绑定、今日配额 / 重置今日计数、接话覆盖、群风格与群记忆。
- **单聊管理**：顶部「所有单聊 · 默认」改 `direct` 开关与单聊默认预设，左侧列表选用户，右侧改
  预设绑定、访问档位、按用户覆盖、会话与聊天记录、今日配额 / 重置今日计数。

保存只提交改动的那一段（只改绑定不会重写预设，只改预设不会重写绑定）。

模型预设弹窗里的「复用提示词缓存 / 缓存有效期」只在 `provider = gemini` 时有用，
见 [`CACHING.md`](CACHING.md)。

## 新增一个角色

四步，顺序不能反：

1. `config/models.py`：加 `ROLE_XXX` 常量，并加进 `LLM_ROLES` 与 `ROLE_LABELS`；
   `RoleBindings` 加同名字段。**没接线的角色不要加进 `LLM_ROLES`**——配置里能填、
   系统不认，比没有这个字段更糟。
2. `Settings.profile_for_role`：有别的兜底来源（像表情打标读 `stickers.learn_profile` 那样）就在这里补。
3. `app.py` 装配：`presets_in_use()` 会自动把它算进去，`role_profiles` 会自动带上，
   不需要改 `wanted`。消费点用 `pool.for_role(ROLE_XXX)` 或 `settings.llm_for_role(...)` 取。
4. 控制台：`schema.py` 不需要改（角色下拉由 `role_labels` 驱动），前端也不用改。

`tests/test_roles.py` 锁住兜底规则与校验；新增角色时在那里加一条断言即可。

## 常见误配

| 现象 | 原因 |
|---|---|
| 预设配了没反应 | 没设成类型默认，也没被任何群 / 单聊绑定——它只是一份存在配置里的预设 |
| 角色配了没反应 | 指向的 id 拼错——不会静默退回，启动会报错；先看启动日志 |
| 后台任务比对话还贵 | 预设里没写 `join_prefilter`，回落到该预设的 `chat` |
| 单聊没有接话预筛 | `join_prefilter` 只对群聊生效，单聊会清空该角色 |
| 模型条目报缺少 key | 每套模型各自维护 `api_key`，不再从顶层 `llm` 继承 |
| 保存后默认预设被改 | 默认预设不可删除、id 不可改；删除其他预设时绑定会回落到它 |
| 今日突然换了便宜模型 | 当天轮数达到角色预设的 `downgrade.max_turns`，页面显示「已降级」，可重置今日计数 |
