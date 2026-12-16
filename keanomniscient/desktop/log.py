"""Append-only display of saved observations. Clearing it never touches SQLite."""
from datetime import datetime

from PyQt6.QtGui import QColor, QTextBlockFormat, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import TextEdit

from .ui import INFO, MUTED, NEGATIVE, NORMAL, POSITIVE, WARNING, seats, show, stamp


def change_text(event, t):
    tags = event["tags"]
    if "missing" in tags:
        return t("Not in the latest complete sweep of this scope."), WARNING
    color = INFO
    if "seats_returned" in tags:
        color = POSITIVE
    elif "no_seats" in tags:
        color = NEGATIVE
    elif "waitlist" in tags:
        color = WARNING
    parts = [t("Listed")] if "listed" in tags else []
    changes = event["changes"]
    for field in dict.fromkeys(("available", "enrolled", "waitlisted", "status", "capacity", *changes)):
        if field in changes:
            old, new = changes[field]
            label = "Waitlist" if field == "waitlisted" else field.replace("_", " ").capitalize()
            parts.append(f"{t(label)} {show(old)} → {show(new)}")
    return "    ".join(parts) or t("Updated"), color


class ObservationLog(TextEdit):
    def __init__(self, parent):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.document().setMaximumBlockCount(1000)
        self.setStyleSheet('TextEdit { background: #191919; border: 1px solid #383838; '
                           'border-radius: 6px; padding: 8px; font-family: Consolas, "Microsoft YaHei UI"; '
                           'font-size: 14px; color: #e6e9ed; }')
        self.auto_scroll = True

    def copy_log(self):
        if self.textCursor().hasSelection():
            self.copy()
        else:
            QApplication.clipboard().setText(self.toPlainText())

    def follow(self, enabled):
        self.auto_scroll = enabled
        if enabled:
            bar = self.verticalScrollBar()
            bar.setValue(bar.maximum())

    def write(self, message, color=NORMAL, time=None):
        bar = self.verticalScrollBar()
        follow = self.auto_scroll and bar.value() >= bar.maximum() - 2
        # A separate cursor leaves the user's selection and scroll position alone.
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        block = QTextBlockFormat()
        block.setBottomMargin(5)
        if not self.document().isEmpty():
            cursor.insertBlock(block)
        else:
            cursor.setBlockFormat(block)
        style = QTextCharFormat()
        style.setForeground(QColor("#929ca8"))
        time = time or datetime.now().strftime("%H:%M:%S")
        cursor.insertText(f"[{time}]  ", style)
        style.setForeground(QColor(color))
        cursor.insertText(message, style)
        if follow:
            bar.setValue(bar.maximum())

    def change(self, event, t, *, historical=False):
        text, color = change_text(event, t)
        self.write(f"{event['name']}  {event['term']}    {text}", color,
                   stamp(event["observed_at"], date=historical))

    def result(self, batch, t, seen):
        changed = {event["section_id"] for event in batch.events}
        fresh = False
        for row in batch.received:
            sid = row["section_id"]
            if sid not in seen and sid not in changed:
                self.write(f"{row['name']}  {row['term']}    {t('Seats')} {seats(row, t)}    "
                           f"{t('Waitlist')} {show(row['waitlisted'])}    {show(row['status'])}",
                           NORMAL, stamp(row["observed_at"], date=False))
                fresh = True
            seen.add(sid)
        for event in batch.events:
            self.change(event, t)
        if not batch.received:
            self.write(t("No sections returned. Last known values shown."), WARNING)
        elif not fresh and not batch.events:
            self.write(t("Checked {n} sections. No changes.", n=len(batch.received)),
                       MUTED, stamp(batch.checked, date=False))
