"""English source strings and Simplified Chinese UI text. Catalog values stay verbatim."""
import re


ZH = {
    "KeanOmniscient public course catalog observer": "KeanOmniscient 公开课程目录观测终端",
    "Run without a command to open the interactive workspace.": "省略子命令即可打开交互终端。",
    "interface language": "界面语言", "local SQLite database": "本地 SQLite 数据库",
    "open the bundled CPS history offline in a temporary database": "在临时库中离线查看 CPS 历史样本",
    "open the independent December 3 experiment offline": "离线查看 12 月 3 日的独立实验",
    "open the legacy loopback-only web view": "打开本机只读网页",
    "list publicly searchable terms, subjects and locations": "列出可查询的学期、学科和地点",
    "open the interactive workspace": "打开交互终端", "print one plain-text frame and exit": "输出一次纯文本快照后退出",
    "cycles, or 0 to continue until interrupted": "采集轮次，0 为持续运行", "seconds between cycles": "轮次间隔（秒）",
    "incremental section sweeps": "逐页扫描教学班", "cheap scope-level aggregate polling": "获取范围汇总计数",
    "maintain and poll a section watchlist": "管理和轮询关注列表",
    "section name to watch (use --term for its term)": "关注的教学班全名，使用 --term 指定学期",
    "one serial process, one catalog session, shared cooldown": "串行调度，共享目录会话和冷却时间",
    "check database and collector health": "检查数据库与采集状态", "mark stalled scans as failed": "将超时采集标记为失败",
    "show this help message and exit": "显示帮助并退出", "options": "选项", "optional arguments": "选项",
    "positional arguments": "位置参数", "expected a catalog code": "请输入有效的目录代码",
    "--rounds must be nonnegative and --interval must be positive": "--rounds 不能为负数，--interval 必须大于 0",
    "--port must be between 1 and 65535": "--port 须介于 1 和 65535 之间",
    "watch --add needs --term": "watch --add 需要指定 --term", "watching": "已关注", "removed": "已移除",
    "Watchlist is empty.": "关注列表为空。",
    "The public catalog did not return JSON": "目录未返回 JSON", "Unexpected public catalog response": "目录返回格式异常",
    "observe: watchlist is empty, watch channel disabled": "关注列表为空，本次未启用轮询",
    "observe needs at least one enabled channel": "至少需要一个可用的采集通道",
    "Sections": "教学班", "Courses": "课程", "Activity": "动态", "Collector": "采集",
    "Changes": "变化", "Coverage": "覆盖范围", "Offline sample": "离线样本",
    "Ready": "就绪", "Starting": "启动中", "Running": "监控中", "Stopping": "停止中",
    "Stopped": "已停止", "Cooldown": "冷却中", "Start": "开始", "Stop": "停止",
    "Edit Courses": "编辑课程", "Select Courses": "选择课程", "Search": "查找",
    "Selected courses": "已选课程", "Interval": "间隔", "Confirm": "确认", "Cancel": "取消",
    "↑↓ Move   Space Select   Tab Next   Esc Cancel": "↑↓ 移动   空格 勾选   Tab 下一项   Esc 取消",
    "{n} selected": "已选 {n} 个班", "{n} course": "{n} 个班", "{n} courses": "{n} 个班",
    "Loading terms…": "正在获取学期…", "Searching…": "正在查课…",
    "Select courses to start monitoring.": "选择要监控的课程。",
    "No matching sections in this term.": "这个学期没有找到匹配的教学班。",
    "No terms returned by the catalog": "目录未返回学期",
    "Unexpected sections in targeted response": "目录返回了未选择的教学班",
    "Some sections were not returned. Last known values shown.": "部分班级未返回，保留上次结果。",
    "Enter a course number like CPS3320.": "请输入课程编号，例如 CPS3320。",
    "Enter a course number to find sections.": "输入课程编号查找教学班。",
    "Enter to select courses": "按回车选择课程", "Enter to start": "按回车开始监控",
    "Press Enter to search": "按回车查课", "Search to retry": "点击查找重试",
    "Monitoring started": "已开始监控", "Monitoring stopped": "已停止监控",
    "Last checked": "上次检查", "Last checked {n}s ago": "{n} 秒前检查",
    "Last checked {n}s ago · next check in {m}s": "{n} 秒前检查 · {m} 秒后再次检查",
    "Last checked {n}s ago · checking…": "{n} 秒前检查 · 正在检查…",
    "Waiting for the first check…": "正在等待首次检查…", "Enter at least 5 seconds.": "间隔至少为 5 秒。",
    "Covered": "覆盖", "Ever seen": "累计", "Seen ≤30m": "近30分钟", "Stale": "过期",
    "Latest": "最新", "Has seats": "有余位", "Full": "无余位", "Unknown": "未知", "Missing": "缺席",
    "Section": "教学班", "Term": "学期", "Title": "课程名称", "Enrl/Cap": "人数/容量",
    "Wait": "候补", "Status": "状态", "Unlimited": "不限", "Seats": "余位", "Available": "余位",
    "Enrolled": "已选", "Capacity": "容量", "Waitlist": "候补", "Listed": "出现", "Updated": "更新",
    "Seats back": "恢复余位", "Now full": "余位归零", "Location": "地点", "Course": "课程",
    "Name": "名称", "Seat counts": "席位报告", "Term name": "学期名称", "Location name": "地点名称",
    "Local receipt time": "本地接收时间",
    "Raw catalog counts. OpenSections is not a seat count.": "目录原始计数。OpenSections 不代表有余位的班数。",
    "No data yet. Run keanomniscient in a terminal to select courses.": "暂无数据。在终端运行 keanomniscient 选择课程。",
    "Enter the section name as it appears in the catalog.": "请输入目录中的完整教学班名。",
    "Sweep": "扫描", "Pulse": "范围脉冲", "Poll": "轮询", "Requests": "请求", "Events": "事件",
    "ok": "完成", "error": "错误", "running": "运行中", "cancelled": "已取消",
    "Not in the latest complete sweep of this scope.": "本范围最近一次完整扫描未返回该班。",
    "Returned by this sweep.": "本次扫描返回了该班。",
    "At least one channel is required": "至少启用一个通道",
    "Enable at least one channel": "至少启用一个通道",
    "Sweep and pulse need at least one term code": "扫描和范围脉冲需要至少一个学期代码",
    "A collector is already running for this database": "此数据库已有采集进程",
    "Collector stopped": "采集已停止", "Collector stalled": "采集已超时",
    "Collector interrupted": "采集已中断", "Unexpected section row": "教学班记录格式错误",
    "Section identity or term did not match the search": "教学班标识或学期与查询不符",
    "Section subject did not match the search": "教学班学科与查询不符",
    "Section location did not match the search": "教学班地点与查询不符",
    "Unexpected section listing view": "目录视图格式错误",
    "Unexpected section listing fields or search error": "目录字段格式异常或查询失败",
    "Unexpected keyword search response": "关键词查询结果格式异常",
    "Pagination changed during the scan": "扫描期间分页发生变化",
    "Total item count changed during the scan": "扫描期间记录总数变化",
    "A section appeared twice during the scan": "同一页内出现重复教学班",
    "A section appeared twice across pages": "不同页中出现重复教学班",
    "The public catalog page did not provide a guest verification token": "公开目录未提供访客会话令牌",
    "Could not open": "无法打开", "Unavailable": "不可用", "Recorded": "已记录",
    "Local history": "本地历史", "Filters": "筛选", "New": "新增",
    "Monitoring": "监测", "Collect": "采集", "Run a sweep to refresh": "重新扫描可更新",
    "No changes yet": "暂无变化", "Seat counts from sections": "逐班余位统计",
    "Public catalog HTTP": "公开目录 HTTP", "Catalog connection failed": "目录连接失败",
    "Catalog search error": "目录搜索错误", "Retry": "重试", "Never": "从未",
    "Samples only support the workspace, term and doctor. Collection is disabled.":
        "样本只支持终端、term 和 doctor，已禁止采集。",
    "KeanOmniscient web view": "KeanOmniscient 只读网页",
}

CHANNELS = {"sweep": "Sweep", "pulse": "Pulse", "watch": "Poll", "lookup": "Search"}


class Translator:
    def __init__(self, lang="en"):
        self.lang = lang

    def __call__(self, english):
        return ZH.get(english, english) if self.lang == "zh" else english

    def channel(self, kind):
        return self(CHANNELS.get(kind, kind))

    def log(self, message):
        if self.lang != "zh":
            return message
        # Keep catalog codes, diagnostic keys and values intact in the session log.
        line = self.error(message.strip())
        for source, target in (
            ("Catalog cooldown until", "目录冷却至"), ("cooldown until", "冷却至"),
            ("not returned by the catalog", "目录未返回"), ("observe - gap", "观测 · 请求间隔"),
            ("next ", "下次 "), (" in ", " 还有 "), ("waiting ", "等待 "), ("seconds", "秒"),
            ("saved ", "已保存 "), ("sections", "个教学班"), ("pages", "页"), ("page ", "页 "),
            ("events", "条事件"), ("requests", "次请求"), ("anomalies", "条异常"),
            ("Sweep ", "扫描 "), ("sweep ", "扫描 "), ("watch ", "轮询 "), ("pulse ", "范围脉冲 "),
            ("anomaly ", "异常 "), (" at ", " 接收时间 "),
        ):
            line = line.replace(source, target)
        return line

    def error(self, message):
        text = str(message)
        if self.lang != "zh":
            return text
        if text.startswith("Catalog cooldown until "):
            return "暂停查询至 " + text.split()[-1]
        if text.startswith("--gap must be at least "):
            return "--gap 至少为 " + text.split()[-2] + " 秒"
        if text.startswith("minimum seconds between catalog requests"):
            return f"目录请求最短间隔，默认 {text.split()[-1].rstrip(')')} 秒"
        interval_hint = re.fullmatch(r"seconds, minimum (\d+) \(default (\d+)\)\. 0 disables (\w+)\.", text)
        if interval_hint:
            return f"默认 {interval_hint[2]} 秒，至少 {interval_hint[1]} 秒，设为 0 关闭"
        for prefix, label in (("the following arguments are required: ", "缺少必填参数："),
                              ("unrecognized arguments: ", "无法识别的参数："),
                              ("ambiguous option: ", "选项不明确：")):
            if text.startswith(prefix):
                return label + text[len(prefix):]
        if text.startswith("argument "):
            for source, target in (
                ("not allowed with argument ", "不能同时使用参数 "), ("argument ", "参数 "),
                ("expected a catalog code", self("expected a catalog code")),
                ("expected one argument", "需要一个值"), ("invalid choice", "无效选项"),
                ("choose from ", "可选值为 "), ("invalid int value", "需要整数"),
                ("invalid float value", "需要数字"),
            ):
                text = text.replace(source, target)
            return text
        interval = re.fullmatch(r"(\w+) interval must be 0 or at least (\d+) seconds", text)
        if interval:
            return f"{self(interval[1])}间隔必须为 0 或至少 {interval[2]} 秒"
        for prefix in ("Public catalog HTTP", "Catalog connection failed", "Catalog search error"):
            if text.startswith(prefix):
                return self(prefix) + text[len(prefix):]
        return self(text)
