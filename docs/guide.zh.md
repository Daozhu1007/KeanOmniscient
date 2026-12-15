# 使用指南

[返回首页](../README.zh.md) · [English](guide.md)

## 主界面与选课

运行 `keanomniscient --lang zh`。启动时只读取本地数据。打开**编辑课程**才会获取公开学期。用 **Tab** 或 **Shift+Tab** 切换控件，也可以直接点击。主屏支持用 **← →** 在按钮间移动。

在弹窗里，从课程输入框按 **↑** 或 **Shift+Tab** 切到学期。按 **Enter** 打开列表，用 **↑↓** 选择，再按 **Enter** 确认。支持 `CPS3320`、`CPS 3320`、`CPS*3320`、`CPS-3320`、`3320` 和完整班号。搜索仅限当前选中的学期。

按**空格**勾选或取消。清空输入框会列出所有学期的已选班。**确认**保存全部选择，**Esc** 关闭弹窗并放弃修改。运行中更新选课会在下一次请求生效，已经发出的请求可能先完成。

程序只检查选中的班。首次联网建立访客会话，两个请求的起点至少相隔 5 秒。选中 31 到 60 个班需要分两批查询。调大间隔可降低检查频率。**动态**显示所选班最近 100 条变化以及本次会话最近的启停记录。按 **Tab** 切到动态区域，用 **Page Up**、**Page Down** 翻页，**Home** 回到最新记录。

## 本地数据

`--db 路径` 优先于环境变量 `KEANOMNISCIENT_DB`。默认情况下，源码和可编辑安装使用 `data/observations.sqlite3`，普通安装使用当前用户的 KeanOmniscient 应用数据目录。选课、上次选择的学期、间隔和观测记录都保存在这个数据库中。

`--sample` 和 `--sample-dec3` 分别创建独立的临时数据库。交互演示预选三个班，查询只使用随包附带的历史记录。`--sample term --once` 可查看整个样本的纯文本快照。[样本来源](observations.zh.md)

## 独立命令

下面的命令独立于交互监控。`watch --add`、`watch --list` 和 `watch --remove` 操作同一份本地选课列表。其余示例会访问公开目录。

```powershell
keanomniscient catalog
keanomniscient collect --term 2027SPW --subject CPS
keanomniscient pulse --term 2027SPW --subject CPS
keanomniscient watch --add 'CPS*3962*W01' --term 2027SPW
keanomniscient watch --list
keanomniscient watch --poll
keanomniscient observe --term 2027SPW --subject CPS --sweep-interval 1800 --pulse-interval 300 --watch-interval 120
```

单通道采集默认执行一轮，`--rounds 0` 表示持续运行。示例中的 `observe` 间隔只适用于该命令的调度器。`term --once` 和重定向输出使用纯文本快照。`serve` 保留原有的本机只读网页。

## 常见问题

- **暂无变化**。查看底部的检查时间。首次观测建立基线，相同响应只更新检查时间。
- **过期或不可用**。本次查询没有返回某个班。程序会保留上次的数据，直到再次查到它。
- **冷却中**。程序会等待到提示的重试时间。收到 HTTP 403 时停止监控，重新启动前请核实访问情况。
- **数据库已占用**。同一数据库只允许一个采集器运行，请在原终端停止它。
- **异常中断**。运行 `keanomniscient doctor` 查看状态。确认采集器已停止后，可用 `doctor --repair` 将超时任务标记为失败，已提交的观测会保留。
