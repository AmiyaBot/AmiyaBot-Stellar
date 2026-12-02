# AGENTS.md

给在本仓库工作的协作者（AI 或人类）的**规则摘要**。这里只放规则和指路；
每条规则的正文在 `docs/` 里，只写一处。项目是什么、怎么分层，看 `README.md` 与 `docs/ARCHITECTURE.md`。

## 协作方式

默认动作是「改一处 → 跑测试 → 同步文档」，不是重构架构。
要动分层、换技术栈、改依赖方向，先跟人确认。

## 命令

```bash
.venv/bin/python -m pip install -e ".[dev]"   # 必须用 pip：uv 会因 jieba 的 sdist 中断
.venv/bin/python -m pytest -q                 # 默认离线，不选集成用例
.venv/bin/python -m pytest -m integration     # 显式运行：真实 MCP 与本地回环 HTTP
.venv/bin/ruff check src tests                # 零告警（含未使用的 noqa）
.venv/bin/stellar                             # 启动；--rescue 为配置救援模式
make up                                       # Docker：构建 + 启动 + 清理
```

## 三条红线

1. **分层：框架依赖只允许出现在胶水层。**
   允许 `import amiyabot` 的只有 `integrations/qq/` 与装配层的 `gateway.py` / `app.py` / `__main__.py`。
   依赖方向与其余约束见 `docs/ARCHITECTURE.md` §分层；守卫是 `tests/test_isolation.py`。
2. **契约与文案只有一处来源。**
   跨模块的 Protocol / dataclass 只加在 `core/contracts.py`，实现层不另造结构。
   **异常不进对话**：出错只记日志与回复记录，不向群里发兜底句（会被别的机器人接话成循环）。
   其余用户可见文案只写在各模块顶部的常量区（位置见 `docs/ARCHITECTURE.md` §核心契约），
   不写在函数体里。
3. **配置只有一个来源。**
   只读 `config.yaml`：不读 `.env`，不被环境变量覆盖，不 `os.environ.get`。
   凭据跟着所属段落走（`llm.api_key` / `mcp.auth_token` / `web.api_key` / `tts.api_key`）。
   改配置结构时同步 `config.yaml.example` 与 `docs/CONFIGURATION.md`；守卫是 `tests/test_config.py`。

## 改动前先看

改任何模块之前，查 `docs/TESTING.md` 的「改动前先看」表：它列出每个模块对应的文档分册与守门用例。
用例是规则的可执行副本，改对应模块前先看它锁住了什么。

## 注释与文档

- 注释说「为什么」和「不这样做会坏什么」。代码已经说清的事，不再复述。
- 一行是默认，一个注释块不超过 5 行。需要更长：要么代码有问题，要么解释该进 `docs/`。
- 只在非显然的约束处注释：外部系统限制、调用顺序要求、本地看不见的失败场景。
- 不写日期、实测数据、调试过程、工单编号，也不写「以前是……」。研究过程留在 `docs/`，
  改动经过留给 commit message。
- 不留裸 `# TODO:`：要么带理由和 issue 号，要么别留。
- 文档只写「现在是什么、该怎么调」。**文档写错比没写更贵**，行为变了就同步 `docs/` 对应分册。

`tests/test_doc_hygiene.py` 守着其中能机器检查的部分：工单编号、日期戳、测试地图的完整性。

## 代码形状

入参是 Protocol 而不是具体客户端、用户可见文案只从常量区取、日志带 `session_key` + `stage`。
写之前先看同目录的邻居怎么写，照着现有的形状：

```python
async def _reply_error(
    self, ctx: RequestContext, exc: BaseException, *, stage: str, rec: dict[str, Any] | None = None
) -> None:
    """记下异常就结束，不向群里回任何兜底文案。"""
    if rec is not None:
        rec["status"] = STATUS_ERROR
        rec["error"] = {"type": type(exc).__name__, "stage": stage, "message": clip(str(exc), 1000)}
    get_logger(ctx.session_key, stage=stage).warning(f"error suppressed err={type(exc).__name__}")
```

控制台前端的布局、控件与界面文案规则见 `docs/CONFIGURATION.md` §控制台前端。

## 工作区边界

| 区域 | 规则 |
|---|---|
| `src/`、`tests/` | 可自由修改，改完必须跑测试 |
| `docs/`、`README.md`、`AGENTS.md` | 可改；行为变了不更新等于没做完 |
| `frontend/` | 只用于重建 `assets/vendor`；`node_modules` 不入库，产物入库。运行时只读入库的产物，不依赖 node |
| `src/stellar/webui/assets/vendor/` | 不手改：改 `frontend/entry.js` 后重跑 `npm run build` |
| `config.yaml.example` | 改配置结构时同步 |
| `config.yaml` | **绝不提交**：含真实凭据，已在 `.gitignore` |
| `data/`、`logs/`、`resource/` | **不要写入或删除**：运行期生成。`data/` 里是学了数周的群风格与群记忆，删了等于归零 |
| `LICENSE` | 改许可协议要人拍板 |
| `.venv/` | 只用来跑命令，不改内部文件 |

## 提交前

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
```

两条都自己跑过再交付，不要「应该能过」。

## AI 回复格式

- 只输出可运行代码或最小 diff。
- 不要输出决策过程、方案对比、结论总结。
- 代码块外的解释最多 3 条，每条不超过一句话。
