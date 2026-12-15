# KeanOmniscient

[English](README.md) · **简体中文**

在终端里监控你选中的 KeanWISE 教学班。上方查看余位、候补和课程状态，下方查看最近发生的变化。程序只读取 [KeanWISE 公开目录](https://kean-ss.colleague.elluciancloud.com/Student/Courses)，无需登录，也不会替你注册课程。

![课程监控主屏，三个班的当前状态及最近的余位、已选人数和状态变化](docs/assets/activity-zh.png)

## 安装与启动

使用 Python 3.10 或更高版本和 [uv](https://docs.astral.sh/uv/)，在项目根目录运行以下命令。

```powershell
uv tool install --python 3.10 .
keanomniscient --lang zh
```

如果找不到命令，运行 `uv tool dir --bin`，将输出的目录添加到 PATH。也可以在自己的 Python 环境执行 `python -m pip install -r requirements.txt`，然后用 `python omniscient.py --lang zh` 启动源码。

## 第一次选课

1. 在**编辑课程**上按 **Enter**。首次打开弹窗时会加载公开学期。
2. 选择学期，输入 `CPS3320` 并按 **Enter** 查课。也支持纯课号 `3320` 和完整班号 `CPS*3320*W01`。
3. 按 **↑↓** 移动，按**空格**勾选。可以切换学期、继续搜索其他课程，之前的选择会保留。
4. 从列表按 **Tab** 到**确认**，回车保存。回到主界面，再按一次 **Enter** 开始监控。

![春季温州校区的 Python Programming，已勾选 W01 和 W03](docs/assets/picker-zh.png)

**下次运行 `keanomniscient` 后按一次回车即可开始。** 已选课程、上次选择的学期和检查间隔会保存在本机。

## 监控期间

- **编辑课程**可以直接增删监控对象。清空搜索框查看所有已选班，按 **Esc** 放弃修改。移除最后一个班会自动停止监控。
- **间隔**默认为 5 秒。选中秒数，输入至少为 5 的整数并回车。程序每批最多查 30 个班，串行发送请求。选课较多、正在查课或服务器要求等待时，实际检查周期会延长。
- **Ctrl+C** 停止监控，空闲时退出。**Ctrl+Q** 停止并退出。主屏按 **Ctrl+L** 切换语言。

**余位**显示目录报告的剩余名额和总容量。有余位的班仍可能显示 *Waitlisted*。第一次检查建立基线，后续记录两次检查之间的净变化。时间取本机收到响应的时刻，短暂出现又消失的余位可能无法捕捉。

## 离线体验

```powershell
keanomniscient --sample --lang zh
keanomniscient --sample-dec3 --lang zh
```

两种样本模式都能查看真实历史变化、练习搜索和勾选，禁用联网监控，退出即清除临时选择。省略 `--lang zh` 默认使用英文。

[使用指南与独立命令](docs/guide.zh.md) · [程序架构](docs/architecture.zh.md) · [样本来源](docs/observations.zh.md) · [测试说明](docs/testing.zh.md)
