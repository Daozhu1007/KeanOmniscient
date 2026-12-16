<p align="center"><img src="assets/logo.png" width="128" alt="KeanOmniscient 标志"></p>
<h1 align="center">KeanOmniscient</h1>

KeanOmniscient（KO）是一个开源的 KeanWISE Self-Service 课程目录监控工具。
可以查询教学班，并持续观察余位、已选人数、候补人数和目录状态。
KO 只读取[公开课程目录](https://kean-ss.colleague.elluciancloud.com/Student/Courses)，无需登录，也不会替你注册课程。
Windows 桌面版提供简体中文和英文界面。

<p align="center"><img src="docs/screenshots/v1.0.0-monitor-zh.png" width="900" alt="KeanOmniscient v1.0.0 课程监控窗口，显示两个 CPS3320 教学班和观测日志"></p>

## 下载

从[最新发行版](../../releases/latest)获取 Windows x64 版本。两个下载包都包含 Python 和 Qt，需要 Windows 10 1809 或更高版本。

| 下载 | 使用方法 |
| --- | --- |
| 便携版 | 直接运行 `KeanOmniscient_v1.0.0_Portable.exe`。 |
| 安装版 | 运行 `KeanOmniscient_v1.0.0_Setup.exe`，创建开始菜单快捷方式、可选的桌面快捷方式和卸载程序。 |

两个版本使用同一个[本地数据目录](#本地数据)。

## 使用桌面版

1. 点击 **添加课程**。已有监控列表时点击 **编辑课程**。
2. 选择学期，输入 `CPS3320` 并按回车。也可以输入纯课号 `3320` 或完整班号 `CPS*3320*W01`。
3. 勾选要监控的教学班。切换学期或继续搜索会保留已勾选的班级。点击 **查看已选** 可检查或移除，点击 **确定** 保存，按 **Esc** 放弃修改。
4. 点击 **开始监控**。下次打开时会恢复列表、学期和检查间隔。

<p align="center"><img src="docs/screenshots/v1.0.0-picker.png" width="900" alt="KeanOmniscient v1.0.0 选课窗口，搜索 2027SPW 学期的 CPS3320"></p>

启动时只加载本地记录。上方的**上次检查**时间表示数据的新鲜度。第一次成功检查只建立基线。监控期间可以继续编辑列表，移除最后一个班会停止监控。点击**停止监控**或关闭窗口时，程序会等待已经发出的请求结束。

### 看懂结果

| 字段 | 含义 |
| --- | --- |
| **余位 / 容量** | 目录报告的剩余名额和总容量。有余位的班仍可能显示 *Waitlisted*。 |
| **已选** | 最近一次观测报告的已选人数。 |
| **候补** | 最近一次观测报告的候补人数。 |
| **目录状态** | 目录返回的状态；本次响应没有返回该班时显示**未返回**并保留上次数值。 |
| **观测日志** | 每批检查结果以及相邻两次观测之间的净变化，时间为本机接收响应的时刻。两次检查之间短暂出现又消失的变化可能看不到。 |
| **历史记录** | 按页查看每次观测。双击某个教学班可直接打开它的历史。 |

**检查间隔**默认 5 秒，最短 5 秒。请求串行发送，每批最多查询 30 个教学班。查课、分批检查和服务器冷却可能延长实际间隔。**自动滚动**、**复制**和**清空**只影响日志显示，历史数据仍保存在本地数据库。

按 **Ctrl+L** 或点击右上角 **⋯** 菜单，可以在 **English** 和 **简体中文** 之间切换界面语言。

<details>
<summary>观测历史</summary>

<img src="docs/screenshots/v1.0.0-history.png" width="900" alt="KeanOmniscient v1.0.0 历史记录窗口，逐条显示观测记录">

</details>

## 本地数据

Windows 上默认保存在 `%LOCALAPPDATA%\KeanOmniscient`。可通过环境变量 `KEANOMNISCIENT_DB` 指定其他数据库路径。

| 路径 | 内容 |
| --- | --- |
| `observations.sqlite3` | 观测记录、变化事件、扫描、监控列表和设置。 |
| `ko-settings.ini` | 界面语言偏好。 |

在源码目录内运行 `dist\KeanOmniscient.exe` 时，会与源码程序共用 `data\observations.sqlite3`。单独复制到其他目录后使用当前用户的数据目录。复制可执行文件不会携带个人历史。同一个数据库同时只能运行一个采集器。请勿公开或共享这个数据目录。

## 工作原理

桌面版使用 PyQt6 和 QFluentWidgets。一个 Qt 工作线程独占 asyncio 事件循环、访客 `requests` 会话和全部 SQLite 访问。选课窗口和监控共用同一个会话，轮流发送请求，两次请求之间遵守最小间隔。

目录客户端使用访客验证令牌读取公开的 Ellucian 目录。查课使用学期、学科或关键词过滤，并逐条核对返回的教学班名称。监控按教学班 ID 每批最多查询 30 个班。每次响应立即写入 SQLite；存储层会与该班最近一次观测比较，在已选、余位、候补或状态变化时写入一条事件。某次响应漏掉的班保留上次数值并标记为**未返回**。收到 HTTP 403 会停止监控；限流和临时故障会进入持久化的冷却期。

- [架构说明](docs/architecture.md)
- [Windows 构建与源码说明](docs/Windows-Build.md)

## 命令行

不启动桌面版也可以使用同一套观测核心。命令行需要 Python 3.10 或更高版本以及 `requirements.txt` 中的依赖。

```powershell
python -m pip install -r requirements.txt
python omniscient.py catalog
python omniscient.py collect --term 2027SPW --subject CPS
python omniscient.py watch --add "CPS*3320*W01" --term 2027SPW
python omniscient.py observe --term 2027SPW --subject CPS --sweep-interval 1800 --pulse-interval 300 --watch-interval 120
```

`--db 路径` 可以指定数据库。`doctor` 检查数据库与采集状态。`serve` 打开旧版本机只读网页。单通道采集命令默认执行一轮，`--rounds 0` 持续运行直到手动中断。完整参数见 `python omniscient.py --help`。

## 从源码运行

在 Windows 上使用 64 位 Python 3.10 或更高版本，在仓库根目录运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python.exe desktop.py
```

生成便携版可执行文件：

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm KeanOmniscient.spec
```

输出为 `dist\KeanOmniscient.exe`。打包和许可证说明见 [Windows 构建说明](docs/Windows-Build.md)。运行 `python -m pytest tests -q` 和 `python verify.py` 可执行自动化检查。

请使用自己的账号运行 KO，并遵守所在学校关于自动化请求的规定。软件按现状提供，不附带任何担保。

项目原始代码采用 [MIT 许可证](LICENSE)。Windows 发行包包含 GPL 许可的 Qt 绑定和控件，详见[二进制许可与上游源码](docs/Windows-Build.md#source-and-licenses)。

由 Limitime 维护。[GitHub](https://github.com/Daozhu1007) · [Bilibili](https://space.bilibili.com/477852567)
