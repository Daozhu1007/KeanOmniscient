# KeanOmniscient

公开教学班目录的本地观测终端。全量扫描（sweep）提供逐班底账，范围脉冲（pulse）记录范围计数，关注列表（watch）定向轮询指定教学班。三条通道写入同一个 SQLite，终端直接读库。

## 启动

需要 Python 3.10+。在项目目录运行：

```powershell
python -m pip install -r requirements.txt
python omniscient.py term
```

交互终端的按键：`↑↓` 选择、`Enter` 看单班统一历史、`/` 搜索、`1-4` 排序、`*` 关注、`?` 帮助、`q` 退出。命令行的 `:sort`、`:term`、`:filter`、`:watch`、`:unwatch`、`:clear` 可直接输入。刷新时按 `section_id` 保持选中对象，选中行始终在可视窗口内。

非交互环境（日志、截图、无 TTY）用快照模式：

```powershell
python omniscient.py term --once
```

旧的只读 Web 视图保留，但不再是开发重点：

```powershell
python omniscient.py serve
```

打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。

## 统一持续观测（推荐）

三条通道现在可以留在**同一个进程**里跑，共享一个访客会话、一个请求节奏和一份冷却状态：

```powershell
python omniscient.py observe --term 2027SPW --subject CPS --sweep-interval 1800 --pulse-interval 300 --watch-interval 120
```

`observe` 串行调度三条通道，不并发、不缩短 `--gap`。通道最短间隔为扫描 300 秒、脉冲 60 秒、关注 60 秒；`0` 表示禁用该通道。要求至少一个 `--term` 才能启用扫描或脉冲，关注通道从关注列表读取。冷却是**全局**的：任一范围的 `Retry-After` 或失败退避会阻塞所有通道，换范围不能绕过。单独跑 `collect` / `pulse` / `watch` 仍然可用，但同一数据库同一时间只接受一个采集进程。

`--gap` 是相邻目录请求的最小间隔，默认 5 秒，最低 1 秒。`collect`、`pulse` 和 `watch` 使用 `--rounds 0` 持续运行。目录明确拒绝访问时，采集进程记录失败并以退出码 `1` 结束，`observe` 会停止所有通道。

## 三条观测通道

**全量扫描**逐页提交。每读到一页就写入该页的教学班观测，并立刻与本机已知的同一教学班上一次取值比较，生成事件。不必等完整扫描结束。跨页重复 `section_id` 会在提交前中止扫描，不会写进半份快照。

```powershell
python omniscient.py collect --term 2027SP --term 2027SPW --rounds 0 --interval 300
```

**范围脉冲**先请求访客令牌，再取第一页，记录该范围的 `TotalItems`、`OpenSections`、`OpenAndWaitlisted` 和分面计数。SQLite 的 `scans.requests` 与 CLI 都记录实际请求次数，包括连接重试。三个计数任一变化都会生成事件，标签区分升/降，事件计数按实际写入记录。

```powershell
python omniscient.py pulse --term 2027SPW --subject CPS --rounds 0 --interval 300
```

**关注列表**用公开搜索的 `keyword` 条件按教学班名定向查询。一轮 = 1 次访客令牌请求 + 每个班 1 次定向请求（旧实现是每个班重新取令牌，请求数翻倍）。行内脏字段现在会写入 `anomalies` 并在输出里显示。

```powershell
python omniscient.py watch --add 'CPS*3962*W01' --term 2027SPW
python omniscient.py watch --list
python omniscient.py watch --poll --rounds 0 --interval 120
```

## 数据语义

- **统一历史**：事件和查询都以 `section_id` 为主键维度，跨扫描范围、跨通道拼接。不同范围采到同一个班时，它们进入同一条历史。
- **最新状态先于筛选**：`latest()` 先取每个班的最新观测，再应用学期/地点/余位/关键词筛选。已无余位的班不会再因为旧的“有余位”记录出现在 `seat=open` 结果里。
- **覆盖、活跃、累计分开**：终端的 `COVERED` 是各范围最近一次完整扫描覆盖的班级（最近已知的目录状态，不保证现在仍可见）；`LIVE` 是最近 30 分钟有观测的班级；`CUMUL` 是历史上发现过的全部班级；`FRESH` 给出覆盖清单的新旧；`COVER` 列出数字来自哪一轮扫描及其时间。`ANOMALIES` 与 `EVENTS/1H` 单独计数。
- **增量事件**：逐班比较上一次观测值，字段包括占用、余位、容量、候补、目录状态、席位字段、课程与地点。事件在页面到达时落库，带本次观测时间、上次观测时间和事件写入时间；终端 `TAPE` 显示观测时间与距今时间，`DETAIL` 显示完整三种时间。
- **出现 / 缺席**：只有同范围上一轮完整扫描存在时才生成。缺席事件的时间取本轮扫描结束；扫描中断不会产生缺席事件。
- **脉冲变化**：范围计数变化时写入一条 `SCOPE PULSE` 事件。它只表示聚合变化，不等于逐班事实。
- **异常字段**：非整数、负数、声称已报告但字段不全等值写入 `anomalies`，对应席位字段置空，不参与差值计算。
- **采集健康**：扫描带心跳，进度逐页更新。中断、心跳超时或任何未预期异常都会把扫描状态转为 error，已写入的逐页观测保留，不会被标成“缺席”。

自检：

```powershell
python omniscient.py doctor
python omniscient.py doctor --repair
```

检查项包括 SQLite 完整性、卡死扫描、跨学期重复 ID、已报告但缺值的席位、孤立事件和异常计数。`--repair` 只把心跳超时的 running 扫描改成 error。

## 12 月 2 日真实观测实验

2027 冬春选课从北京时间 2026 年 11 月 25 日 06:00 暂停至 12 月 2 日 08:59，09:00 重开。`2027SPW` 的 `CPS 3962`、`CPS 4150` 和 `CPS 4222` 所有班级均在限制调整清单中。[温州肯恩大学公告](https://www.wku.edu.cn/en/node/5738)

实验窗口为北京时间 08:30–09:30。脉冲每 300 秒采样 `2027SPW·CPS`，关注通道每 120 秒轮询这三个课程的 `W01` 班，观察 `status`、`waitlisted` 和 `available`。用独立实验库固定关注名单，启动前用 `watch --list` 确认仅有下列三班。

```powershell
$experimentDb = 'data/experiment-2026-12-02.sqlite3'
foreach ($experimentSection in @('CPS*3962*W01', 'CPS*4150*W01', 'CPS*4222*W01')) {
    python omniscient.py --db $experimentDb watch --add $experimentSection --term 2027SPW
}
python omniscient.py --db $experimentDb watch --list
```

08:30 在前台启动单个采集进程，禁用全量扫描，相邻请求至少间隔 5 秒。

```powershell
python omniscient.py --db data/experiment-2026-12-02.sqlite3 observe --term 2027SPW --subject CPS --sweep-interval 0 --pulse-interval 300 --watch-interval 120 --gap 5
```

09:30 在同一窗口按 `Ctrl+C`，进程以退出码 `130` 结束。中断时正在采集的一轮记为 `error`，已提交的观测保留。退出后可用 `python omniscient.py --db data/experiment-2026-12-02.sqlite3 doctor` 检查库完整性。

## 边界

采集器使用公开课程搜索页签发的临时访客会话，串行请求。保存教学班标识、学期、课程名、地点、目录状态、席位计数、观测时间、范围计数和异常记录。原始响应与会话凭据只在进程内处理。

公开目录没有源侧事务时间，所有时间都是本机收到响应的时间；相互抵消的注册/退选不可见。目录 `Available` 与 `Capacity - Enrolled` 可能不一致，两者分别保存。终端只读本地 SQLite，只绑定回环地址的 Web 视图同样只读。

来源能力探测记录见 [FINDINGS.md](FINDINGS.md)；2026-11-26 的初始观测见 [RESEARCH.md](RESEARCH.md)。
