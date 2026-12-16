"""Shared labels and read-only Fluent tables."""
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidgetItem
from qfluentwidgets import TableWidget

from ..i18n import Translator
from ..queries import parse_time


ZH = {
    "Course Monitor": "课程监控", "Monitored sections": "监控课程",
    "Add courses": "添加课程", "Edit courses": "编辑课程", "History": "历史记录",
    "Add the sections you want to monitor.": "添加想要监控的教学班，即可开始检查余位。",
    "Start monitoring": "开始监控", "Stop monitoring": "停止监控",
    "Check interval": "检查间隔", "seconds": "秒", "Next check": "下次检查",
    "Checking…": "检查中…", "Retry in": "重试倒计时", "Loading…": "加载中…",
    "Observation log": "观测日志", "Auto-scroll": "自动滚动", "Clear": "清空",
    "Copy": "复制", "Copy selection or entire log": "复制选中内容或全部日志",
    "Clear the display only": "只清空显示，保留历史数据",
    "More": "更多",
    "Stop monitoring first.": "请先停止监控。",
    "Course title": "课程名称", "Seats / Cap.": "余位 / 容量", "Status": "目录状态",
    "Not returned": "未返回", "Not checked": "待检查",
    "Course number, e.g. CPS3320": "输入课程编号，如 CPS3320",
    "Show selected ({n})": "查看已选（{n}）",
    "Showing all selected sections. Uncheck to remove.": "这里列出所有已选教学班，取消勾选即可移除。",
    "Select sections to monitor. You can search again without losing your picks.":
        "勾选要监控的教学班。继续查找其他课程时，已勾选的班级会保留。",
    "Saving…": "保存中…", "Close": "关闭", "Previous": "上一页", "Next": "下一页",
    "Page {n}": "第 {n} 页", "No observations yet": "暂无观测记录",
    "Received": "接收时间", "Find": "搜索", "OK": "确定",
    "Search to retry": "点击搜索重试",
    "Loaded {n} monitored sections.": "已加载 {n} 个监控教学班。",
    "Monitoring {n} sections every {s}s.": "已开始监控，共 {n} 个教学班，检查间隔 {s} 秒。",
    "Monitoring stopped.": "监控已停止。",
    "Monitoring stopped. {error}": "监控已停止。{error}",
    "Checked {n} sections. No changes.": "检查完成，{n} 个教学班，暂无变化。",
    "No sections returned. Last known values shown.": "本次未返回教学班，保留上次结果。",
    "Updated selection. {n} sections.": "已更新监控列表，共 {n} 个教学班。",
    "Interval set to {s}s.": "检查间隔已设为 {s} 秒。",
    "Retry at {time}": "将在 {time} 重试", "Closing…": "正在关闭…",
    "Missing from this response. Showing last known values.": "本次查询未返回，保留上次结果。",
    "Cannot open database": "无法打开数据库",
    "At least 5 seconds. Searches and server delays can extend the interval.":
        "最短 5 秒。查课、分批检查和服务器等待可能延长实际间隔。",
}


class Text(Translator):
    def __call__(self, english, **values):
        label = ZH.get(english) if self.lang == "zh" else None
        label = label or super().__call__(english)
        return label.format(**values) if values else label


MUTED = "#acb4bf"
INFO = "#8ecdf5"
POSITIVE = "#80d7a1"
NEGATIVE = "#ff9999"
WARNING = "#ffcc80"
NORMAL = "#e6e9ed"


def stamp(value, *, date=True):
    time = parse_time(value)
    if time is None:
        return "—"
    return time.astimezone().strftime("%Y-%m-%d %H:%M:%S" if date else "%H:%M:%S")


def show(value):
    return "—" if value is None or value == "" else str(value)


def seats(row, t):
    if row.get("seat_counts") == "unlimited":
        return t("Unlimited")
    if row.get("available") is None and row.get("capacity") is None:
        return "—"
    return f"{show(row.get('available'))} / {show(row.get('capacity'))}"


def key(row):
    return row["name"], row["term"]


def make_table(headers, stretch, parent):
    table = TableWidget(parent)
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(38)
    table.setWordWrap(False)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    header.setMinimumSectionSize(60)
    header.setSectionsClickable(False)
    table.horizontalHeaderItem(stretch).setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return table


def cell(table, i, j, value, *, color=None, center=False, tip=None):
    text = show(value)
    item = table.item(i, j)
    if item is None:
        item = QTableWidgetItem()
        table.setItem(i, j, item)
        if center:
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    item.setText(text)
    item.setToolTip(tip or text)
    item.setForeground(QColor(color or NORMAL))
    return item


COURSE_HEADERS = ("Section", "Course title", "Term", "Seats / Cap.", "Enrolled", "Waitlist", "Status")


def fill_courses(table, rows, t, *, checking=False, unavailable=()):
    offset = int(checking)
    table.setUpdatesEnabled(False)
    table.setRowCount(len(rows))
    for i, row in enumerate(rows):
        stale = key(row) in unavailable or row.get("missing")
        status = row.get("status") if row.get("observed_at") else t("Not checked")
        description = t("Last checked") + "  " + stamp(row.get("observed_at"))
        cell(table, i, offset, row["name"], center=True, tip=row["name"] + "\n" + description)
        cell(table, i, offset + 1, row.get("title"))
        cell(table, i, offset + 2, row["term"], center=True, tip=row.get("term_name"))
        color = MUTED if stale else POSITIVE if (row.get("available") or 0) > 0 else NORMAL
        cell(table, i, offset + 3, seats(row, t), center=True, color=color, tip=description)
        cell(table, i, offset + 4, row.get("enrolled"), center=True)
        cell(table, i, offset + 5, row.get("waitlisted"), center=True)
        cell(table, i, offset + 6, t("Not returned") if stale else status, center=True,
             color=WARNING if stale else None, tip=show(status) + "\n" + description)
    table.setUpdatesEnabled(True)
