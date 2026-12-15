# 课程监控测试

[返回首页](../README.zh.md) · [English](testing.md)

## 离线检查

安装[依赖](../requirements.txt)后，在仓库根目录执行以下命令。

```powershell
python verify.py
python -m unittest discover -s tests -v
```

自动化测试使用临时 SQLite 数据库、随包提供的公开课程记录和模拟响应。兼容性测试会短暂启动本机回环网页服务。全程无需连接 KeanWISE。

| 测试 | 检查内容 |
| --- | --- |
| [终端交互](../tests/test_workspace.py) | 初始焦点、键盘导航、跨学期多选、取消与确认、重启、调整间隔、变化合并、运行中增删课程及停止。 |
| [查课与轮询](../tests/test_monitor.py) | 访客会话复用、搜索分页、精确匹配、62 个班分为 30、30、2 三批、目录漏回某个班、旧关注记录、冷却与恢复、拒绝访问及中断等待。 |
| [命令行与存储](../tests/test_observer.py) | 旧数据库、不同范围下的同班比较、部分失败、调度、样本隔离、命令兼容和本机网页。 |
| [自检](../verify.py) | 采集请求次数、重复分页、拒绝访问、全局冷却、数据库互斥及终端行为。 |

键盘测试覆盖英文和简体中文，每种语言都在 64×22、80×24、120×32、160×46 四种尺寸下运行。手动体验可使用 `keanomniscient --sample` 或 `keanomniscient --sample-dec3 --lang zh`，两者都使用临时选课列表。

## 完整流程

用独立的空数据库按[首页说明](../README.zh.md#第一次选课)选课并开始监控。按 **Ctrl+C** 停止，再按 **Ctrl+C** 退出。使用同一路径重新启动，检查是否可以直接按 **Enter** 开始监控。

Windows 安装包验证通过 ConPTY 从仓库外启动已安装的可执行文件。以下画面来自 Textual 实际渲染。

[首次启动](assets/empty.png) · [勾选两个班](assets/picker-zh.png) · [等待开始](assets/ready.png) · [监控中](assets/running.png) · [历史变化](assets/activity-zh.png)

2026 年 12 月 15 日的独立联网验证在 `2027SPW` 搜索 `CPS3320`，从四个班中勾选 W01 和 W03。两次定向查询都只返回这两个班，状态均保持 Closed，余位均为 0/24。临时库写入四条观测，变化记录为零。[离线样本](observations.zh.md)提供了真实发生过的余位和状态变化。

## 本地耗时

```powershell
python tests/benchmark.py data/observations.sqlite3
```

[基准脚本](../tests/benchmark.py)只读打开源数据库，在临时备份上执行。预热一次后取 15 次同步调用耗时的中位数，不计终端绘制和网络耗时。[此前的测量记录](benchmark.txt)对应旧版界面。
