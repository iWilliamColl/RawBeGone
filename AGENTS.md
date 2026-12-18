# 生肉退散 RawBeGone — 开发规范

> 生肉退散，熟肉放行！自动检测中文字幕。

| 属性 | 内容 |
|---|---|
| 插件名称 | **生肉退散** |
| 插件 ID / 主类 | `RawBeGone` |
| 插件目录 | `plugins.v3/rawbegone` |
| 配置前缀 | `rawbegone_` |
| 作者 | iWilliamColl |
| 当前版本 | `0.2.0`（Alpha，尚未发布） |
| 目标平台 | MoviePilot V3（`system_version: ">=3.0.0"`） |
| Python | 3.14 |
| 仓库 | `RawBeGone`（独立仓库） |

本文档是本仓库面向开发者与 AI Agent 的**共享开发规范主版本**。`CLAUDE.md` 通过 `@AGENTS.md` 引用本文档，只补充 Claude Code 专属约定。

文中关于 MoviePilot 宿主行为的陈述均带标注：

- **【源码确认】**：已在 MoviePilot v3.3.5 源码中核实。
- **【推测/未实测】**：根据源码推断或尚未在真实宿主中验证，修改相关逻辑前必须重新核实。

---

## 1. 项目介绍及插件身份

生肉退散是一款 MoviePilot V3 插件。它在 MoviePilot 整理（转移）文件**之前**，检查实际视频文件中是否存在可确认的简体中文对白字幕：

- 有简中字幕的「熟肉」放行；
- 没有简中字幕的「生肉」记录，并在强制模式下取消整理；
- 无法确定的标记为待复核。

插件只读检测，不修改、不移动、不删除任何源文件。

### 仓库结构

```text
RawBeGone/
├── README.md                      # 面向用户的项目首页
├── AGENTS.md                      # 本文档：共享开发规范
├── CLAUDE.md                      # Claude Code 专属约定，引用本文档
├── docs/
│   ├── progress.md                # 开发进度
│   └── environment.md             # 私人环境记录（.gitignore，不入库）
├── package.v3.json                # 插件市场元数据，键为 RawBeGone
├── plugins.v3/rawbegone/
│   ├── __init__.py                # 插件主类 RawBeGone、事件处理、配置表单、详情页
│   ├── probe.py                   # ffprobe 调用与字幕流解析
│   ├── subtitles.py               # 外挂字幕匹配、文本提取、SRT/ASS 解析、编码识别
│   ├── lang.py                    # 中日韩字符占比、简繁判定（内置特征字表，不依赖 OpenCC）
│   ├── hardsub.py                 # 画面内嵌字幕（硬字幕）有无检测
│   ├── detector.py                # 汇总裁决
│   ├── store.py                   # 检测缓存、记录、放行名单
│   └── pyproject.toml             # 插件依赖声明
└── tests/v3/rawbegone/            # pytest 离线测试
```

模块职责边界：

- `probe.py`、`subtitles.py`、`lang.py`、`detector.py` 是**纯逻辑模块**，不导入任何 `app.*` 宿主模块，可在无宿主环境下独立测试。
- `store.py` 封装插件数据读写，宿主存储接口通过参数或适配层注入，便于测试替换。
- `__init__.py` 是唯一与宿主直接耦合的模块：事件注册、配置解析、表单、详情页、通知。

## 2. MoviePilot 官方 GitHub 仓库

| 仓库 | 分支 | 用途 |
|---|---|---|
| [jxxghp/MoviePilot](https://github.com/jxxghp/MoviePilot) | `v3` | 宿主后端：插件加载、事件、整理流程、SDK 源码 |
| [jxxghp/MoviePilot-Plugins](https://github.com/jxxghp/MoviePilot-Plugins) | `main` | 官方插件源码、市场索引、开发文档、质量检查脚本 |
| [jxxghp/MoviePilot-Frontend](https://github.com/jxxghp/MoviePilot-Frontend) | `v3` | 插件配置页、详情页的渲染 |

查阅宿主行为时优先看以下位置（MoviePilot `v3` 分支）：

- `app/sdk/`：插件稳定 SDK 入口。
- `app/sdk/events.py`：事件 SDK 导出（注意：**不**导出 `TransferInterceptEventData`）。
- `app/schemas/event.py`：链式事件数据类，含 `TransferInterceptEventData`。
- `app/schemas/types.py`：`EventType`、`ChainEventType` 枚举。
- `app/runtime/events.py`：`eventmanager.register` 实现与优先级。
- `app/modules/filemanager/transhandler.py`：整理拦截事件的触发点 `__intercept_transfer`。

## 3. 官方开发指南及必读文档

开始任何开发任务前必须阅读（以 MoviePilot-Plugins `main` 分支最新版为准）：

1. [插件开发指南（V3）](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Plugin_Development.md) —— 主文档，目录结构、生命周期、SDK、依赖、测试、发布清单。
2. [仓库与发布指南](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Repository_Guide.md) —— `package.v3.json` 字段、版本选择、Release 规则。
3. [常见问题](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/FAQ.md) —— 消息、缓存、存储等专题。
4. [存储多实例开发](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/storage-instances.md) —— `FileItem.storage` 可能是实例 ID 而非内置类型。
5. [插件 API 专题](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/V3_API_Response_Adaptation.md) —— 需要注册插件 API（如放行名单管理）时阅读。

官方指南原则：**文档与运行时行为不一致时，以 MoviePilot V3 当前宿主代码和测试为准。** 本文档中的宿主事实同样遵循这一原则，宿主升级后应重新核实。

## 4. 当前 NAS 运行环境

### 已知的官方镜像事实

- MoviePilot 官方镜像自带静态 `ffmpeg` / `ffprobe` 8.1.1，位于 `/usr/local/bin`。**【源码确认】**
- 镜像内 Python 版本为 3.14.7。**【源码确认】**
- 插件与宿主运行在**同一 Python 进程和依赖环境**中，没有独立虚拟环境。（官方指南）

### 私人环境记录

部署方式、目录映射、下载器、整理方式、存储与通知等信息涉及用户私人环境，**不得写入公开文档**。这些信息记录在 `docs/environment.md`，该文件已加入 `.gitignore`，不入库、不推送。开发进度记录在 `docs/progress.md`。

开发与调试时以 `docs/environment.md` 为准，不得猜测；不得在代码中写死任何路径、存储 ID 或账号。

## 5. V3 插件开发规范

以下规则来自官方 V3 指南，本仓库必须遵守：**【源码确认】**

- 新插件放在 `plugins.v3/<插件ID小写>/__init__.py`，主类名即插件 ID：`plugins.v3/rawbegone/__init__.py` 中定义 `class RawBeGone(_PluginBase)`。
- 市场元数据写入仓库根目录 `package.v3.json`，键名为 `RawBeGone`。
- 测试放在 `tests/v3/rawbegone/`，**不得**放进插件源码目录（市场同步会把源码目录整体复制到运行目录）。
- 代码中的 `plugin_version` 必须与 `package.v3.json` 的 `version` 一致。
- 不得在模块导入期或类定义期启动任务、访问网络、读写数据库或调用 ffprobe。
- 运行数据不得写入插件源码目录（插件更新时源码目录会被替换）。
- 优先从 `app.sdk` 导入；禁止新代码使用 `app.core.*`、`app.helper.*`、`app.utils.*`、`app.sdk._legacy`，禁止直接操作 `app.db.models.*`。
- 需要定位自身插件 ID 时使用 `self.__class__.__name__`，以兼容虚拟分身。

本插件的类级元数据：

```python
class RawBeGone(_PluginBase):
    plugin_name = "生肉退散"
    plugin_desc = "生肉退散，熟肉放行！自动检测中文字幕。"
    plugin_version = "0.2.0"
    plugin_author = "iWilliamColl"
    plugin_config_prefix = "rawbegone_"
```

`package.v3.json` 中 `name`、`description`、`version`、`author` 必须与上述类属性一致，`system_version` 为 `">=3.0.0"`。实际代码以 `plugins.v3/rawbegone/__init__.py` 为准。

## 6. SDK、生命周期及依赖管理

### 6.1 导入

```python
from app.sdk.plugin import _PluginBase
from app.sdk.events import eventmanager, Event
from app.sdk.logging import logger
from app.schemas.types import ChainEventType
from app.schemas.event import TransferInterceptEventData  # app.sdk.events 未重新导出
```

### 6.2 生命周期方法

| 方法 | 本插件中的职责 |
|---|---|
| `init_plugin(config)` | 解析配置、填充默认值、校验取值（非法 `mode` 回退为 `observe`）；必须允许重复调用 |
| `get_state()` | 返回 `enabled` 且 `mode != "off"` |
| `get_form()` | 返回配置表单 JSON 与默认配置模型（见第 12 章） |
| `get_page()` | 返回详情页：检测记录、放行名单 |
| `get_api()` | 返回插件 API 声明（放行名单增删等）；没有则返回空列表 |
| `stop_service()` | 释放资源；本插件不创建常驻线程，应可安全重复调用 |

`init_plugin` 中不得调用 ffprobe 或扫描目录。

### 6.3 事件注册

```python
class RawBeGone(_PluginBase):

    @eventmanager.register(ChainEventType.TransferIntercept, priority=90)
    def on_transfer_intercept(self, event: Event) -> None:
        """整理前检测字幕，强制模式下按裁决取消整理。"""
        data: TransferInterceptEventData = event.event_data
        if not data or not self.get_state():
            return
        try:
            verdict = self._judge(data)          # 内部自限时，见第 14 章
            if self._mode == "enforce" and self._should_cancel(verdict):
                data.cancel = True
                data.source = self.plugin_name
                data.reason = f"生肉退散：{verdict.summary}"
        except Exception as err:                 # 任何异常一律放行
            logger.error(f"生肉退散检测异常，已放行：{err}")
```

- `eventmanager.register(etype, priority=10)`：`priority` 只对链式事件生效，数值越小越先执行，默认 10。**【源码确认】**
- 本插件使用 `priority=90`（`EVENT_PRIORITY`），在默认优先级的插件之后执行，以便看到其他插件已做的拦截：已被取消则直接返回，不重复检测，也不把 `cancel` 改回 `False`。
- 链式事件处理器以「模块名 + 限定名」为键登记（`app/runtime/event/registry.py` 的 `EventRegistry.add`），插件重载时同名处理器会被替换，不会重复注册。**【源码确认】**
- 示例为示意，实际实现以 `__init__.py` 为准。

### 6.4 依赖管理

- 依赖写在 `plugins.v3/rawbegone/pyproject.toml` 的 `project.dependencies`，宿主安装到共享环境；与核心依赖冲突时安装会被拒绝。**【源码确认】**
- 不提交 `uv.lock`，不在插件代码中执行 `pip` 或 `uv`。**【源码确认】**
- 首版**不引入第三方运行时依赖**：简繁判定使用内置特征字表，不依赖 OpenCC；字幕编码识别使用标准库；媒体分析调用镜像自带的 `ffprobe`/`ffmpeg`。
- 新增任何依赖前必须评估体积、与宿主核心依赖的兼容性，并在 PR 说明中写明理由。

## 7. 字幕检测工作流程

对每个触发拦截事件的整理项：

1. **启用检查**：插件未启用或 `mode == "off"` → 直接返回（不改 `cancel`）。
2. **目录项**：`fileitem.type == "dir"`（蓝光原盘）→ `skip`（直接返回，不检测、不记录）。首版不检测原盘。
3. **附属文件**：外挂字幕、音轨等非视频整理项 → 查找同组主视频的裁决，按第 8.3 节联动处理。
4. **范围过滤**：
   - 媒体类型不在 `media_types` → `skip`；
   - `categories` 非空且媒体二级分类不在其中 → `skip`；
   - `exempt_chinese_original` 为真且原始语言为中文 → `skip`。
5. **放行名单**：命中 → `pass`（记录来源为人工放行）。
6. **缓存**：以「路径 + 大小 + mtime」为指纹命中 → 复用裁决。
7. **检测**（总耗时受 `timeout` 约束）：
   1. `probe.py` 调用 `ffprobe` 列出字幕流（编码、语言标签、标题）。
   2. 对文本字幕流（SRT/ASS/SSA/MOV_TEXT/WebVTT）用 `ffmpeg` 提取文本：一次调用导出全部文本轨，最多 8 条，每条只读影片前 30 分钟（`-t 1800`）；合并导出失败时在剩余预算内逐条重试。
   3. `subtitles.py` 匹配同目录的外挂 ASS/SSA/SRT，识别编码并解析对白。
   4. `lang.py` 计算中日韩字符占比与简繁判定。
   5. `detector.py` 汇总得出裁决与依据。
8. **写入**缓存与检测记录。
9. **执行**：观察模式只记录；强制模式按第 11 章决定是否设置 `cancel`。
10. **通知**：`notify` 开启时累积到汇总通知（见第 16 章）。

## 8. 整理前事件拦截机制

### 8.1 事件与数据

- 事件：`ChainEventType.TransferIntercept`，值 `transfer.intercept`。**【源码确认】**
- 数据类：`TransferInterceptEventData`，从 `app.schemas.event` 导入；`app.sdk.events` 未重新导出。**【源码确认】**
- 输入字段：`fileitem`、`meta`（可选）、`mediainfo`、`target_storage`、`target_path`、`transfer_type`、`options`。**【源码确认】**
- 输出字段：`cancel`、`source`、`reason`。**【源码确认】**
- 触发位置：`app/modules/filemanager/transhandler.py` 的 `__intercept_transfer`，位于**任何写入、建目录、源文件清理之前**。**【源码确认】**

### 8.2 触发点

- **单文件**：带 `meta`，`options={"over_flag": ...}`。**【源码确认】**
- **蓝光原盘目录**：`fileitem.type == "dir"`，`meta=None`、`options=None`，整个目录只触发一次。**【源码确认】**
- **不会触发**：覆盖策略已拒绝、预览、无集号特典（存在 `skip_reason`）的整理项。**【源码确认】**

### 8.3 附属文件

- 外挂字幕、音轨等附件作为**独立整理项各自触发一次**，`meta` 继承自同目录主视频。**【源码确认】**
- 拦截主视频**不会**连带拦截附件，插件必须自行联动：主视频被取消时，属于它的附件也应取消，避免媒体库中出现只有字幕没有视频的孤儿文件。**【源码确认】**
- 附件与主视频的归组规则以 `subtitles.py` 的匹配逻辑为准；附件先于主视频到达时，应能就地完成主视频检测或使用缓存。

### 8.4 调用语义

- 链式事件在**整理线程中同步调用，无超时**。插件处理慢会直接拖慢整理。**【源码确认】**
- 处理器抛出的异常会被捕获并继续执行，宿主只读取 `cancel`：**抛异常前未设置 `cancel` 即等于放行**。**【源码确认】**
- 所有处理器**共享同一个事件对象**，按 `priority` 数值从小到大执行（默认 10），后执行者可以改写 `cancel`。**【源码确认】** 因此本插件不得把 `cancel` 从 `True` 改回 `False`（不覆盖其他插件的拦截）。

### 8.5 取消后的宿主行为

设置 `cancel = True` 后：**【源码确认】**

- 返回 `TransferInfo(success=False, message=reason)`。
- 写入一条失败整理历史（`status=False`，`errmsg=reason`；`reason` 为空时显示「未知错误」）。
- 发送 `TransferFailed` 事件（字幕为 `SubtitleTransferFailed`，音频为 `AudioTransferFailed`）。
- **无条件**发送「{标题} SxxEyy 入库失败！」通知（不看 `need_notify`），附带重试按钮。
- 失败计数加一。

### 8.6 `source` 与 `reason`

- `source` 只出现在 debug 日志中，不展示给用户，**插件名称必须写入 `reason`**，例如 `生肉退散：仅检测到繁体中文字幕`。**【源码确认】**
- `reason` 中出现「目标文件」「媒体信息」「识别失败」「不覆盖」等词会改变宿主的失败阶段分类，**必须避开**。**【源码确认】**
- `reason` 应简短、可读，说明裁决与主要依据。

### 8.7 裁决冻结与重新检测

- 插件裁决会被冻结为持久步骤（`kind=plugin_transfer_intercept`）。**【源码确认】**
- 通知中的「重试」、`/redo`、不指定媒体身份的手动整理都**复用原裁决**，插件不会被再次调用。**【源码确认】**
- 只有「重新生成计划」、显式指定媒体身份的手动整理、删除失败历史后重新扫描，才会建立新任务并重新调用插件。**【源码确认】**
- 失败的持久任务**不会**被下载器监控自动重新认领。**【源码确认】**
- 前端「重新整理」按钮实际走哪条路径尚未核实。**【推测/未实测】**

### 8.8 对下载与做种的影响

- 被拦文件的源文件保持不动。**【源码确认】**
- 部分文件被拦的种子不会被打「已整理」标签，移动模式下也不会删种。**【源码确认】**
- 部分被拦的种子可能在每轮下载器轮询中被重扫（空转）。**【推测/未实测】**
- 订阅在下载时已把集号记为已下载，被拦集数订阅不会自动补集或换源。**【推测/未实测】**
- 同时启用补字幕类插件（autosubtitle、subtitleassistant、autosubv2）时，被拦文件不会触发它们的 `TransferComplete` 处理。**【推测/未实测】**

### 8.9 存储

- 本地存储的 `fileitem.storage` 通常为 `"local"`，但用户自定义存储实例 ID 时不同，**不能写死**。**【源码确认】**
- 首版只检测宿主进程可直接读取的本地路径（以 `Path.is_file()` 判断，不写死 `storage`）；无法读取时直接跳过，不检测、不记录。
- 未完成存储实例隔离前，不声明 `supports_storage_instances = True`（官方存储多实例指南）。

### 8.10 调研对比

官方 `plugins.v3` 下没有任何插件注册 `TransferIntercept`；autosubtitle 等补字幕插件都在整理**完成后**工作，与本插件定位不重叠。**【源码确认】** 本插件是该事件较早的使用者，宿主相关行为变更需持续关注。

## 9. 简繁体及字幕完整性判断

### 9.1 文本来源

- 内封文本字幕：SRT、ASS、SSA、MOV_TEXT、WebVTT，由 `ffmpeg` 提取。
- 外挂字幕：ASS、SSA、SRT，由 `subtitles.py` 读取并识别编码（UTF-8/UTF-8 BOM/UTF-16/GB18030/Big5 等，以代码为准）。
- ASS/SSA 只取 `Dialogue` 行的文本，去除 `{...}` 样式标签与 `\N` 等转义；绘图指令行不计入。

### 9.2 语言判定（`lang.py`）

- 计算汉字、假名、谚文等字符占比，区分中文与日文、韩文。日文字幕含大量汉字，必须结合假名占比判断。
- 简繁判定使用**内置特征字表**：统计仅出现在简体或仅出现在繁体中的特征字，按比例判定简体、繁体或简繁混合。**不依赖 OpenCC。**
- 简繁双语字幕（同一轨同时含简繁）视为含简体。

### 9.3 裁决规则（与代码一致）

| 条件 | 裁决 |
|---|---|
| 存在可确认的简体中文对白字幕（内封文本轨或外挂） | `pass` |
| 只有确认的繁体中文字幕 | `block` |
| 没有确认的中文字幕，画面检测到硬字幕（即使另有图形字幕、文本过少等无法确认语言的轨道） | `pass` |
| 只有非中文文本字幕，没有图形字幕，画面未检测到硬字幕 | `block` |
| 只有非中文文本字幕，硬字幕检测不确定 | `review` |
| 没有任何字幕轨，画面也未检测到硬字幕 | `block` |
| 只有图形字幕（PGS/VobSub） | `review` |
| 没有任何字幕轨，硬字幕检测不确定 | `review` |
| 没有任何字幕轨，且关闭了硬字幕检测 | `review` |
| 文本过少，无法判断 | `review` |
| 超时、缺少 `ffprobe`/`ffmpeg`、字幕读取或提取失败、硬字幕检测出错（含抽帧不足、读取失败、缺少尺寸或片长） | `review`（临时，强制模式下也不拦截） |
| 不在检测范围、文件不可读、蓝光目录 | `skip`（不检测、不记录） |

- 语言标签（`chi`/`zho`/`chs`/`cht` 等）与轨道标题**只作辅助**，不能单独决定裁决：标签写简体但文本过少时判 `review`，不放行。
- **检测到字幕优先，语言判断其次**：画面检测到硬字幕即放行，不再因图形字幕、文本过少等无法确认语言的轨道判 `review`。
- 硬字幕检测出错时一律视为临时，不论是哪一步出错，也不论是否已有非中文文本字幕：不写入持久缓存，强制模式下不拦截。
- 已确认只有繁体中文字幕时不检测硬字幕（硬字幕多半也是繁体），直接 `block`。
- 硬字幕只判断有无，**不识别语言**：日文或英文硬字幕的生肉会被放行（漏拦），这是有意的取舍，宁可漏拦不误拦。
- `.iso`、`.vob` 不作为视频检测，按附属文件处理；找不到同名主视频时放行。
- 有国语音轨不代表有中文字幕；种子标题中的「中字」不参与判断。

### 9.4 完整性

- 首版以「是否存在足量的简体中文对白文本」为准，文本行数或字符数低于阈值即为「文本过少」。阈值以 `detector.py` 为准。
- 只有片头、特效、招牌字幕而缺少对白的情况，首版只能部分识别；**对白覆盖度分析**列入后续规划。

## 10. 外挂字幕与硬字幕

### 10.1 外挂字幕（首版）

- 在主视频所在目录查找同名前缀的 `.ass`、`.ssa`、`.srt` 文件，允许语言后缀（如 `.sc.ass`、`.chs.srt`、`.zh-Hans.ass`）；视频主名之后必须紧跟分隔符，避免 `EP01` 误配 `EP010`；不识别 `.!qB` 等未完成下载后缀；每个视频最多分析 12 个外挂字幕。具体规则以 `subtitles.py` 为准。
- 外挂简中字幕可使主视频 `pass`，前提是该字幕也会随视频一起整理（作为附件由宿主整理）。
- 文件读取必须限制大小，防止异常大文件拖慢检测。

### 10.2 硬字幕有无检测（0.2.0）

背景：用户实际片源中，B 站等平台的熟肉是画面内嵌的简体硬字幕，没有任何字幕轨，0.1.0 无法与无字幕的生肉区分（两者都判 `review`）。

实现见 `hardsub.py`，零依赖（纯 Python 加 `ffmpeg`），配置项 `hardsub` 默认开启：

1. **触发条件**：没有确认的简体字幕，且没有确认的繁体字幕，`ffprobe` 读到了主视频流（排除封面图）。
2. **抽帧**：在片长 20%–80% 区间均匀取 16 个时间点，按交错顺序抽取关键帧；只取画面底部 25%，缩放为 640 宽灰度图。
3. **评分**：每行统计相邻像素亮度差 ≥ 35 的「强边缘」密度（只看中间 60% 宽度）；找出密度最高的一段文字带（条带高度的 1/7），要求密度 ≥ 0.06、比带外高 0.04 以上、且位于条带下部。
4. **判定**：命中帧按位置聚类。同一位置命中 ≥ max(4, 有效帧的 25%) → 有硬字幕；≤ 1 → 没有；介于两者 → 不确定；有效帧 < 8 → 未完成（临时）。同一位置命中 6 帧即提前结束。
5. **坏帧回退**：部分文件的解码参数只写在片头，跳转后解出坏帧（ffmpeg 报 `error while decoding`）。前 4 帧中坏帧 ≥ 2 时，改为从头顺序读取、只解码关键帧，用 `select` 按间隔取帧，取够即停。

阈值依据 2026-12-16 两个真实样本的原型确定（见 `docs/progress.md` 第 5 节），只有两例，**需要观察模式积累记录后再调整**。真实样本结果：

| 样本 | 结果 | 耗时（服务器） |
|---|---|---|
| 无字幕 MKV（日版，H.264 High 4:4:4） | 未检测到 → `block`；跳转出现坏帧，退回顺序读取 | 26.8 秒 |
| B 站简体硬字幕 MP4（HEVC） | 检测到 → `pass`；8 帧中 6 帧同位置命中 | 8.1 秒 |

已知局限：

- 不识别语言与简繁，日文、英文、繁体硬字幕都会判为「有硬字幕」。
- 字幕位于画面顶部、竖排、颜色与背景接近、描边很弱时可能漏检，导致熟肉被判 `block`。
- 片源画面本身底部有固定文字（如台标、滚动字幕条）时可能误判为有硬字幕。
- 顺序读取需要读到片长的 80% 处，大文件、慢磁盘上可能超过 `timeout`，此时为临时 `review`。

### 10.3 OCR（后续规划）

- PGS、VobSub 图形字幕仍标记 `review`；硬字幕的语言与简繁识别需要 OCR。
- 引入 OCR 前必须评估：依赖体积、与宿主共享环境的兼容性、CPU/内存占用、单文件耗时能否满足 `timeout`。
- **不得**将视频帧或字幕上传到第三方在线识别服务；OCR 必须本地运行，并作为可选功能默认关闭。

## 11. 检测结果及运行模式

### 11.1 运行模式 `mode`

| 值 | 名称 | 行为 |
|---|---|---|
| `off` | 关闭 | 不检测，不记录 |
| `observe` | 观察（**默认**） | 检测并记录，从不设置 `cancel` |
| `enforce` | 强制 | 检测并记录，按裁决设置 `cancel` |

### 11.2 裁决 `verdict`

| 值 | 名称 | 观察模式 | 强制模式 |
|---|---|---|---|
| `pass` | 熟肉放行 | 记录 | 放行 |
| `block` | 生肉拦截 | 记录 | 取消整理 |
| `review` | 待复核 | 记录 | 按 `review_action`：`block` 取消（默认）/ `pass` 放行；临时原因导致的待复核一律放行 |
| `skip` | 跳过 | 不记录 | 放行 |

- 附属文件跟随主视频的最终执行结果：主视频被取消则附件取消。
- 每条记录至少包含：文件路径、媒体标题与季集、裁决、依据摘要、模式、是否实际拦截、时间。

## 12. 配置页面及管理功能

### 12.1 配置项（键名与默认值必须与代码一致）

| 键名 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `enabled` | bool | `false` | 启用插件 |
| `mode` | str | `observe` | `off` / `observe` / `enforce` |
| `media_types` | list | `["电视剧"]` | 可选 `电视剧`、`电影` |
| `categories` | str | `""` | 逗号分隔的二级分类（如 `日番,国漫`），空表示不限 |
| `exempt_chinese_original` | bool | `true` | 原始语言为中文的媒体跳过 |
| `review_action` | str | `block` | 强制模式下「待复核」的处理：`block` / `pass` |
| `timeout` | int | `60` | 单文件检测总超时（秒） |
| `hardsub` | bool | `true` | 没有确认的中文字幕时检测画面内嵌字幕（只判断有无）；切换后已缓存的裁决失效、重新检测 |
| `notify` | bool | `false` | 发送插件自己的汇总通知 |

配置表单使用 Vuetify JSON 模式（`get_form()`），默认值通过表单返回的模型提供。切换到 `enforce` 时，表单中应有醒目提示：宿主会对每个被拦文件写失败历史并发送「入库失败」通知。

### 12.2 详情页（`get_page()`）

- 最近检测记录：标题、季集、文件名、裁决、依据、是否实际拦截、时间。
- 放行名单：列出已放行文件，支持添加与移除。
- 页面应提示：放行后需在 MoviePilot 中「重新生成计划」或删除失败历史后重新整理，普通「重试」会复用原裁决（见第 8.7 节）。

### 12.3 插件 API

放行名单的增删等交互通过 `get_api()` 注册，路径为 `/api/v1/plugin/RawBeGone/<path>`，均为 `GET` 加查询参数，鉴权使用 `bear`（仅要求登录，未额外校验管理员），不提供匿名接口：

| 路径 | 参数 | 作用 |
|---|---|---|
| `/allow` | `path` | 加入放行名单 |
| `/disallow` | `path` | 移出放行名单 |
| `/clear_cache` | 无 | 清空检测缓存 |

接口返回 `schemas.Response` 三段式（`success`、`message`、`data`）。

## 13. 数据持久化和缓存

### 13.1 存储方式

- 结构化小数据（缓存、记录、放行名单）使用基类 `save_data()` / `get_data()` / `del_data()`，按运行实例自动隔离。
- 不建立插件自有数据库表；如将来数据量增长需要建表，必须遵守官方 V3 事务规则。
- 需要文件时写入 `self.get_data_path()`，不得写入源码目录。

### 13.2 检测缓存

- 缓存键：**文件路径 + 文件大小 + mtime** 组成的指纹。任一变化即视为新文件重新检测。
- 缓存值：裁决、依据摘要、检测时间、检测规则版本（`DETECTOR_VERSION`）、检测时的 `hardsub` 开关。规则版本或 `hardsub` 开关与当前不一致即视为未命中。
- 缓存条目上限 3000，超出时淘汰最旧条目，避免无限增长。
- 超时、缺少 `ffprobe`、读取失败等临时原因得到的 `review` 不写入持久缓存，只在内存保留 10 分钟（供同批附属文件复用），过期后重新检测。

### 13.3 检测记录

- 按时间倒序保存，上限 500 条（`store.py` 的 `DEFAULT_MAX_RECORDS`）。
- 记录用于详情页展示和观察期核对，不包含账号、密钥等敏感信息。

### 13.4 放行名单

- 以文件指纹或路径为键，记录加入时间和备注。
- 放行名单优先级高于缓存与检测：命中即 `pass`。
- 放行只影响本插件的裁决，不能撤销宿主已冻结的旧裁决（见第 8.7 节）。

## 14. 性能优化及异常处理

### 14.1 必须自限时

宿主对链式事件**同步调用且无超时**（第 8.4 节），因此：

- 单文件检测总耗时不得超过 `timeout`（默认 60 秒）。
- 所有 `ffprobe` / `ffmpeg` 子进程必须设置超时，超时后终止子进程，不得遗留僵尸进程。
- 超时记为临时 `review`，强制模式下也只记录不拦截，并在记录中注明。

### 14.2 降低开销

- 先查放行名单与缓存，再调用 `ffprobe`。
- 只提取需要的文本字幕流，且只读取足够判定的文本量，不提取整部视频的全部轨道。
- 找到可确认的简中字幕后立即停止检测其余轨道。
- 外挂字幕读取限制文件大小。
- 不启动常驻线程或自建调度器。

### 14.3 异常一律放行

- 事件处理器最外层必须 `try/except Exception`，任何异常都记录日志后**放行**（不设置 `cancel`）。
- 只有在得到明确裁决后才设置 `cancel`；绝不能在异常路径上留下 `cancel = True`。
- `ffprobe` 不存在、字幕读取失败 → 临时 `review`（不拦截）；文件不可读 → 直接跳过；外挂字幕编码无法识别 → 该字幕视为无法确认。
- 宁可漏拦，不可误伤整理流程。

## 15. 下载、做种及上传保护

- 插件**只读**：不删除、不移动、不重命名、不修改任何源文件或字幕。
- 不调用下载器接口，不删除种子，不修改种子标签，不暂停或重新开始任务。
- 不触发重新下载、不修改订阅状态。
- 被拦文件保持原位，做种不受影响（第 8.8 节）。
- 不向任何第三方服务上传视频、字幕或媒体信息。
- 临时文件（如提取的字幕文本）只写入插件数据目录或系统临时目录，用后即删。

## 16. Telegram 通知

- 插件通知**通过 MoviePilot 消息系统发送**（基类 `post_message()` 或 `app.sdk.services.NotificationHelper`），由用户在 MoviePilot 中配置的渠道（如 Telegram）投递。**插件不直连 Telegram，不保存任何 Bot Token 或 Chat ID。**
- 只有 `notify = true` 时才发送插件自己的**汇总通知**；同一季的多个文件应合并为一条，避免刷屏。
- 宿主在强制模式下会对每个被拦文件另发「入库失败」通知（第 8.5 节），这与插件通知无关，插件无法关闭。文档与界面需向用户说明。
- 通知内容不得包含完整本地路径、账号或其他敏感信息。
- **开发与调试期间不得擅自发送真实通知**；测试中通知发送必须 mock。

## 17. 官方测试及质量检查

### 17.1 本地离线测试（本仓库）

```bash
uv run --python 3.14 --with pytest pytest tests/v3/rawbegone
```

- 测试不得依赖公网、真实下载器、真实 NAS 或用户数据库。
- 纯逻辑模块直接测试；涉及 `app.*` 的部分使用 mock 或桩。
- `ffprobe` 调用通过 mock 子进程输出测试；需要真实媒体样本时使用仓库内生成的小样本，不提交版权内容。
- 新增功能必须同步补充测试；重点覆盖裁决规则、简繁判定、编码识别、超时与异常放行、附属文件联动、缓存指纹。

### 17.2 官方质量检查

官方插件开发指南（`docs/Plugin_Development.md` 第 11 节）给出的检查命令原文如下（假设 `MoviePilot` 与插件仓库位于同一级目录）：

```bash
../MoviePilot/.venv/bin/python -m compileall plugins.v3/myplugin
../MoviePilot/.venv/bin/python .github/scripts/check_plugin_versions.py \
  package.json package.v2.json package.v3.json
git diff --check
```

```bash
../MoviePilot/.venv/bin/python -m pytest tests/v3/myplugin
../MoviePilot/.venv/bin/python tests/run.py
```

在本仓库中的对应做法：

```bash
# Python 编译检查
uv run --python 3.14 python -m compileall plugins.v3/rawbegone
# 空白与冲突标记检查
git diff --check
```

- `check_plugin_versions.py` 与 `tests/run.py` 位于官方 MoviePilot-Plugins 仓库，本仓库不包含。需要时可在本仓库根目录用官方仓库中的脚本执行 `python <官方仓库路径>/.github/scripts/check_plugin_versions.py package.v3.json`，它会校验 `plugin_version` 与 `package.v3.json` 的 `version` 一致、`history` 首项等于当前版本且按语义版本降序。
- 官方测试约定以 `app.plugins.<plugin_id>` 路径导入插件源码；与宿主集成的测试需在宿主虚拟环境中运行。
- 以官方指南最新内容为准，命令变化时同步更新本节。

### 17.3 真实宿主加载检查

离线测试通过不等于可用。发布前至少在 MoviePilot V3 宿主中确认：

1. 插件能被发现、安装、启用、禁用、重载，且不残留资源。
2. `DEBUG=true` 时没有旧导入警告。
3. 拦截事件只注册一次，观察模式下整理流程完全不受影响。
4. 配置页、详情页正常渲染。

**未经实际验证不得宣称测试通过。** 报告中必须区分「离线单元测试通过」与「真实宿主验证通过」。

## 18. GitHub 版本与发布管理

- 版本号遵循语义化版本 `MAJOR.MINOR.PATCH`；`0.x` 阶段表示 Alpha/Beta，接口与行为可能变化。
- 每次发布同步三处：
  1. `plugins.v3/rawbegone/__init__.py` 的 `plugin_version`；
  2. `package.v3.json` 中 `RawBeGone.version`；
  3. `package.v3.json` 中 `RawBeGone.history`：当前版本置顶，按语义版本**从新到旧**排列。
- `package.v3.json` 示例结构：

```json
{
  "RawBeGone": {
    "name": "生肉退散",
    "description": "生肉退散，熟肉放行！自动检测中文字幕。",
    "version": "0.2.0",
    "author": "iWilliamColl",
    "level": 1,
    "system_version": ">=3.0.0",
    "history": {
      "v0.2.0": "新增画面内嵌字幕（硬字幕）检测。",
      "v0.1.0": "首个 Alpha 版本：内封与外挂文本字幕检测、简繁识别、观察/强制模式。"
    }
  }
}
```

实际字段（如 `labels`、`icon`）以仓库中的 `package.v3.json` 为准。官方版本门禁脚本允许 `history` 键带可选的 `v` 前缀，但要求首项与当前版本一致。

- 提交信息使用中文，前缀遵循约定式提交（`feat:`、`fix:`、`docs:`、`test:`、`chore:` 等）。
- 提交信息与 PR 描述中不添加 AI 署名或 `Co-Authored-By`。
- 未经用户授权不得推送、打 Tag、创建 Release 或发布到插件市场。
- 开源许可证尚未确定，正式发布前由作者决定。

## 19. 分阶段开发计划

与 README 路线图一致。

### 0.2.0（当前版本，待真实宿主验收）

- [x] 硬字幕有无检测（抽帧、底部文字带、跨帧位置一致性；坏帧回退顺序读取）
- [x] 无任何字幕且无硬字幕 → `block`；无中文字幕轨但有硬字幕 → `pass`
- [x] 检测规则版本号，规则变化后旧缓存自动失效
- [x] 在服务器宿主容器内对两个真实样本验证检测结果（未经插件安装与整理流程）
- [x] 真实宿主安装、观察模式整理、强制重新安装（重载），配置页与详情页渲染（2026-12-17、12-18）
- [ ] 启用/停用后无残留、`DEBUG=true` 无旧导入警告、强制模式验证

### 0.1.0（已完成，未单独发布）

- [x] `ffprobe` 媒体信息读取与字幕流解析
- [x] 内封文本字幕检测（SRT/ASS/SSA/MOV_TEXT/WebVTT）
- [x] 外挂 ASS/SSA/SRT 匹配与编码识别
- [x] 简繁识别（内置特征字表）
- [x] 汇总裁决 `pass` / `block` / `review` / `skip`
- [x] V3 插件接入、配置页面、详情页
- [x] 观察模式与强制模式
- [x] 附属文件联动拦截
- [x] 放行名单
- [x] 检测缓存与检测记录
- [x] 汇总通知

### 后续规划

- [ ] PGS / VobSub 图形字幕 OCR
- [ ] 硬字幕 OCR：识别硬字幕的语言与简繁
- [ ] 字幕对白覆盖度分析
- [ ] 批量检测
- [ ] 检测统计
- [ ] 更多媒体分类支持与性能优化

每个阶段开始前，先在本章明确范围与验收标准；完成后更新勾选状态与 `history`。

## 20. 部署、验收及回退

### 20.1 首次部署

1. 通过插件市场或本地插件仓库安装（具体方式视发布状态而定）。
2. 保持 `mode = observe`（默认），按需设置 `media_types`、`categories`。
3. 启用插件。

### 20.2 观察期验收

- 让正常下载与整理流程运行一段时间。
- 在详情页逐条核对检测记录：裁决是否与实际字幕一致，有无误判。
- 重点核对 `review` 与 `block` 记录；确认整理耗时没有明显增加。
- 确认观察模式下没有任何文件因本插件整理失败。

### 20.3 启用强制模式前

- **必须经用户明确确认**后才能切换到 `enforce`。
- 向用户说明：每个被拦文件会产生失败历史与「入库失败」通知；被拦集数订阅不会自动换源；放行后需「重新生成计划」。
- 确定 `review_action` 取值。

### 20.4 回退

- **临时回退**：将 `mode` 改为 `off`，或直接停用插件。之后的整理不再受影响。
- **完全移除**：停用并卸载插件。插件数据（缓存、记录、放行名单）随插件数据存储，可按需清理。
- 回退**不会**自动恢复已被拦截的文件，需按下节处理。

### 20.5 被拦文件的恢复整理

源文件仍在原位（第 8.8 节）。恢复方式：

1. 若希望插件今后放行该文件：在详情页加入放行名单；或将 `mode` 切为 `observe`/`off`。
2. 在 MoviePilot 中对该失败记录执行「重新生成计划」，或删除该失败整理历史后重新整理；也可以显式指定媒体身份进行手动整理。
3. **不要**使用通知中的「重试」或 `/redo`：它们复用原裁决，仍会失败（第 8.7 节）。

## 21. AI Agent 工作约定

### 21.1 开始工作前

1. 阅读本文档与 `CLAUDE.md`。
2. 检查 Git 工作区及已有修改，不覆盖未提交的工作。
3. 查阅 MoviePilot 官方 GitHub 最新开发指南。
4. 核实目标 MoviePilot 版本及实际 SDK、事件参数。
5. 明确本次任务范围和验收标准。

### 21.2 开发原则

- 默认使用中文沟通、编写注释和维护文档。
- 遵循 MoviePilot V3 官方插件架构。
- 优先使用官方公开 SDK。
- 优先参考官方已有插件实现。
- 不凭记忆虚构接口和事件参数；宿主行为需标注「源码确认」或「推测/未实测」。
- 保持代码简洁、独立、可测试。
- 避免无关重构和过度设计。
- 不修改 MoviePilot 核心源码。
- 不引入未经评估的重型依赖。

### 21.3 开发优先级

1. 保证下载文件和做种安全。
2. 保证字幕检测结果可靠。
3. 保证 MoviePilot 原有整理流程稳定。
4. 控制 NAS 资源消耗。
5. 完善自动化及用户体验。
6. 保持官方版本兼容性。

### 21.4 测试要求

- 新增功能同步补充 pytest 测试。
- 使用宿主兼容的 Python 环境（3.14）。
- 执行官方插件质量检查（第 17 章）。
- 优先进行本地离线测试。
- 区分单元测试与真实宿主集成测试。
- 未经实际验证不得宣称测试通过。

### 21.5 生产环境保护

- 默认只读调查。
- 首次部署使用观察模式。
- 未经授权不得启用强制拦截。
- 不得删除或移动做种文件。
- 不得擅自重启生产容器。
- 不得擅自重新下载资源。
- 不得擅自发送 Telegram 消息。
- 不得擅自推送 GitHub 或发布插件。
- 不得泄露账号、密钥及敏感配置；不在仓库中写入私人 NAS 地址、账号、目录。

### 21.6 多 AI 协作

- 本文档（AGENTS.md）为共享开发规范主版本。
- CLAUDE.md 维护 Claude Code 专属约定。
- 尊重 Codex 及其他开发者已有修改。
- 不覆盖未提交的工作。
- 修改公共接口（配置键、裁决值、模块边界）时同步更新 README.md 与本文档。
- 记录已经完成、尚未完成及未验证的事项。
- 保持不同 AI 开发会话之间的工作连续性。

### 21.7 完成任务后

报告以下内容：

1. 本次完成的功能。
2. 修改的文件。
3. 测试及验证结果。
4. 未解决问题。
5. 已知风险和兼容性。
6. 部署及回退说明。
