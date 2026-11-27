# PikPakManager

PikPak 网盘本地管理工具：全量扫描 → 按内容去重 → 清理空文件夹 → 文件夹大小排名 → 在网页里点选、拖拽批量删除（文件夹和散文件）。

> 非官方工具，通过 PikPak 客户端接口工作，只用于管理你自己的账号。
> 所有删除都是**移入回收站**，在你清空回收站之前都可以用 `restore` 恢复。

## 功能

| 功能 | 入口 | 说明 |
|---|---|---|
| 全量扫描 | `scan` | 递归列出所有文件。带百分比、速率、预计剩余时间，可随时中断续扫 |
| 重复文件去重 | `report` / `trash` | 按内容 hash 判定，不下载文件。先生成清单核对，再移入回收站 |
| 空文件夹清理 | `clean-empty` | 逐个向 PikPak 实时核验确实为空后才清理 |
| 文件夹大小排名 | `export` | 第 1–2 层文件夹按大小从大到小导出 CSV |
| 网页批量删除 | `ui` | 文件夹 / 散文件两种模式，点选、拖拽框选、按大小快选 |
| 撤销 | `restore` | 恢复本工具移入回收站的全部文件和文件夹 |
| 空间与进度 | `info` | 查看配额用量、扫描进度 |

## 环境要求

- Python 3.9 及以上（在 Windows + Python 3.14 上开发测试）
- 能访问 PikPak 接口的网络

## 安装

```bash
git clone https://github.com/hongbo-ma/PikPakManager.git
cd PikPakManager
python -m venv .venv
```

激活虚拟环境：

```bash
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate
```

安装依赖：

```bash
pip install -r requirements.txt
```

**Windows 可以直接双击 `start_ui.bat`**：第一次运行会自动创建虚拟环境并安装依赖，然后打开网页工具。

下文的命令都假设你在项目目录下并且已激活虚拟环境。没有激活时，把 `python` 换成 `.venv\Scripts\python.exe`（Windows）或 `.venv/bin/python`。

## 快速开始

```bash
python pikpak_dedup.py login              # 1. 登录，会话保存在本地，之后不用再输密码
python pikpak_dedup.py scan               # 2. 全量扫描（只读）
python pikpak_dedup.py report             # 3. 生成重复文件清单
python pikpak_dedup.py trash --dry-run    # 4. 预览将要处理的文件
python pikpak_dedup.py trash              # 5. 移入回收站（会要求输入 yes 确认）
python pikpak_dedup.py clean-empty        # 6. 清理去重后留下的空文件夹
python pikpak_dedup.py ui                 # 7. 打开网页工具，按大小浏览并批量删除
```

扫描速度取决于**文件夹数量**而不是数据量，大约每秒 2 个文件夹。7000 个文件夹约需 50 分钟。中途可以按 Ctrl+C，重新运行同一条命令会从断点继续。

## 命令详解

所有命令都可以用 `-h` 查看参数。

| 命令 | 常用参数 | 说明 |
|---|---|---|
| `login` | | 登录。账号密码可由环境变量 `PIKPAK_EMAIL` / `PIKPAK_PASSWORD` 提供，否则交互输入 |
| `scan` | `--fresh` `--delay 0.25` `--max-seconds N` `-v` | `--fresh` 清空缓存重新扫描；被限流时调大 `--delay`；`--max-seconds` 到时优雅停止并保存进度 |
| `report` | `--min-size 10MB` | 分析扫描结果，生成 `data/duplicates.csv` 和 `data/plan.json`。每组重复保留最早创建的一份 |
| `trash` | `--dry-run` `--min-size 1MB` `--csv 路径` `--yes` | 按计划移入回收站。改过 CSV（把要保留的行 `status` 改成 `KEEP`）后用 `--csv` 执行 |
| `restore` | | 恢复本工具移入回收站的内容，先文件夹后文件 |
| `clean-empty` | `--dry-run` | 清理完全为空的文件夹树。不动顶层的容器目录 |
| `export` | `--depth 2` | 导出文件夹大小排名到 `data/folders_by_size.csv` |
| `ui` | `--port 8765` `--no-browser` | 启动网页工具并打开浏览器。端口被占用时自动往后找 |
| `info` | | 查看空间用量和扫描进度 |

## 网页工具

运行 `python pikpak_dedup.py ui`，浏览器会自动打开 `http://127.0.0.1:8765/?t=…`。

- **导航**：根目录下双击文件夹进入，点顶部面包屑返回。刷新页面会停留在原来的目录。
- **两种模式**：顶部「文件夹」和「散文件」标签切换。散文件指直接放在当前目录下、不属于任何子文件夹的文件。
- **选择**：
  - 单击选中或取消
  - Shift + 单击连选
  - Ctrl + 单击加选
  - 从某一行上按住拖动，连续选中
  - 在空白处按住拖动，框选
  - 拖到列表底部或顶部边缘会自动滚动
  - Ctrl + A 全选当前列表，Esc 取消选择
- **快选**：`<100MB`、`<1GB`、`>10GB` 三个按钮，配合搜索框使用。
- **查看内容**：点文件夹行首的 `▸`，展开显示里面最大的几项。
- **删除**：点底部红色按钮，确认框会列出全部条目和总大小。确认后在后台执行，页面实时显示进度；刷新或关闭页面不会中断，重新打开会自动接上。被跳过的条目会列出原因。
- **退出**：点右上角「退出工具」。

安全设计：

- 只监听 `127.0.0.1`，只有本机能访问。
- 地址里带一次性令牌，并校验 Host，不要把这个地址分享给别人。
- 删除前逐个向 PikPak 实时核对名称和位置，扫描之后被改名或移动的会跳过。
- 设置环境变量 `PIKPAK_UI_READONLY=1` 可进入只读模式，所有删除请求都会被拒绝。

## 工作原理

**去重不需要下载文件。** PikPak 的文件列表接口为每个文件返回一个 40 位的内容 hash。hash 和大小都相同的文件，内容就是完全一样的，所以 10 TB 的网盘也只需要扫描文件列表。

**为什么要有线上核验。** 扫描缓存会过时：你可能在扫描之后往文件夹里放了东西。所以 `clean-empty` 和网页工具在删除前都会实时向 PikPak 核对，对不上的跳过，并在结果里说明原因。

**空间何时释放。** 移入回收站不会立刻释放空间，需要你在 PikPak 里清空回收站。清空之后就无法再用 `restore` 恢复了，所以请先核对。

## 数据文件

所有运行数据都在 `data/` 目录下：

| 文件 | 用途 |
|---|---|
| `token.json` | 登录会话，access token 会自动刷新 |
| `files.jsonl` `folders.jsonl` `done_folders.jsonl` `scan_state.json` | 扫描缓存和断点 |
| `duplicates.csv` `plan.json` | 重复文件清单和去重计划 |
| `trashed.jsonl` `trashed_folders.jsonl` `restored.jsonl` | 操作记录，`restore` 依赖它们 |
| `folders_by_size.csv` | 文件夹大小排名 |
| `*.log` | 运行日志 |

**`data/` 里含有你的文件名和登录会话，已在 `.gitignore` 中排除，不要提交或分享。**

## 常见问题

**提示重新登录**
在终端运行 `python pikpak_dedup.py login`。如果是网页工具里出现的，登录之后回到页面直接重试即可，不用重启工具。

**日志里出现“API 报错，N 秒后重试”**
PikPak 限流了。工具会自动退避重试；频繁出现时调大 `scan --delay`。

**扫描中断了**
重新运行 `python pikpak_dedup.py scan`，会从断点继续。想完全重新扫描用 `--fresh`。

**网页里的数据和实际对不上，或者删除时提示“被改名或移动过”**
扫描之后网盘有了变化。运行 `scan --fresh` 重新扫描，再重启 `ui`。

**去重之后留下很多空文件夹**
运行 `clean-empty`。它只清理确实为空的，里面还有文件的会跳过并列出来。

**端口被占用**
`ui` 会自动往后找可用端口，也可以用 `--port` 指定。

## 测试

```bash
python tests/test_trash_job.py
```

删除任务链路的单元测试：使用假的 PikPak 客户端和临时数据，不需要账号，也不会连接 PikPak。

```bash
python tests/fake_server.py
```

用合成数据启动网页工具，可以手动体验全部功能而不触碰真实网盘。输出的地址同样带令牌。

```bash
pip install playwright
python tests/fake_server.py > fake.log
python tests/ui_test.py --log fake.log
```

浏览器端到端测试，需要本机装有 Microsoft Edge。脚本开头会确认连接的是假数据服务，否则拒绝执行。

## 许可证

GPL-3.0。项目依赖的 [PikPakAPI](https://github.com/Quan666/PikPakAPI) 采用 GPL-3.0-only 许可。

本项目是非官方工具，与 PikPak 没有关联。请遵守 PikPak 的服务条款，使用风险自负。
