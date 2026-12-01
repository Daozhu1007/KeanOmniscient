# KeanOmniscient

公开教学班目录的本地观测终端。三条观测通道写同一个 SQLite：全量扫描（sweep）提供逐班底账，范围脉冲（pulse）用一次请求看全校计数，关注列表（watch）对指定教学班定向轮询。终端直接读库，不经过 Web 后端，也不发送目录请求。

## 启动

需要 Python 3.10+。在项目目录运行：

```powershell
python -m pip install -r requirements.txt
python omniscient.py term
```

交互终端的按键：`↑↓` 选择、`Enter` 看单班统一历史、`/` 搜索、`1-4` 排序、`*` 关注、`?` 帮助、`q` 退出。命令行的 `:sort`、`:term`、`:filter`、`:watch`、`:unwatch`、`:clear` 可直接输入。

非交互环境（日志、截图、无 TTY）用快照模式：

```powershell
python omniscient.py term --once
```

旧的只读 Web 视图保留：

```powershell
python omniscient.py serve
```

打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。

## 三条观测通道

**全量扫描**逐页提交。每读到一页就写入该页的教学班观测，并立刻与本机已知的同一教学班上一次取值比较，生成事件。不必等完整扫描结束。

```powershell
python omniscient.py collect --term 2027SP --term 2027SPW --rounds 0 --interval 300 --gap 2
```

**范围脉冲**只取第一页，记录该范围的 `TotalItems`、`OpenSections`、`OpenAndWaitlisted` 和分面计数。一次请求，适合分钟级轮询。

```powershell
python omniscient.py pulse --term 2027SPW --subject CPS --rounds 0 --interval 60 --gap 2
```

**关注列表**用公开搜索的 `keyword` 条件按教学班名定向查询，一次请求一个班。

```powershell
python omniscient.py watch --add 'CPS*1032*W01' --term 2027SPW
python omniscient.py watch --list
python omniscient.py watch --poll --rounds 0 --interval 45 --gap 2
```

`--gap` 是相邻目录请求的最小秒数，默认 2，最低 1。三条通道共用库级文件锁；同一数据库同一时间只有一个采集进程。`--rounds 0` 持续运行，`Ctrl+C` 停止。

## 数据语义

- **统一历史**：事件和查询都以 `section_id` 为主键维度，跨扫描范围、跨通道拼接。不同范围采到同一个班时，它们进入同一条历史。
- **增量事件**：逐班比较上一次观测值，字段包括占用、余位、容量、候补、目录状态、席位字段、课程与地点。事件在页面到达时落库，带本次观测时间和上一次观测时间。
- **出现 / 缺席**：只有同范围上一轮完整扫描存在时才生成。缺席事件的时间取本轮扫描结束；扫描中断不会产生缺席事件。
- **脉冲变化**：范围计数变化时写入一条 `SCOPE PULSE` 事件。它只表示聚合变化，不等于逐班事实。
- **异常字段**：非整数、负数、声称已报告但字段不全等值写入 `anomalies`，对应席位字段置空，不参与差值计算。
- **采集健康**：扫描带心跳，进度逐页更新。中断或心跳超时后状态转为 error，已写入的逐页观测保留，不会被标成"缺席"。

自检：

```powershell
python omniscient.py doctor
python omniscient.py doctor --repair
```

检查项包括 SQLite 完整性、卡死扫描、跨学期重复 ID、已报告但缺值的席位、孤立事件和异常计数。`--repair` 只把心跳超时的 running 扫描改成 error。

## 边界

采集器使用公开课程搜索页签发的临时访客会话，串行请求，默认相邻请求至少 2 秒。保存教学班标识、学期、课程名、地点、目录状态、席位计数、观测时间、范围计数和异常记录。原始响应与会话凭据只在进程内处理。

公开目录没有源侧事务时间，所有时间都是本机收到响应的时间；相互抵消的注册/退选不可见。目录 `Available` 与 `Capacity - Enrolled` 可能不一致，两者分别保存。终端只读本地 SQLite，只绑定回环地址的 Web 视图同样只读。

来源能力探测记录见 [FINDINGS.md](FINDINGS.md)；2026-11-26 的初始观测见 [RESEARCH.md](RESEARCH.md)。
