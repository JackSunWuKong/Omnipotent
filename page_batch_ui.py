from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from PyQt5.QtCore import Qt, QTimer, QStandardPaths
from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                             QListWidget, QPlainTextEdit, QFileDialog, QMessageBox, QSplitter, QSizePolicy)
from page_batch import Batch, extract


def open_batch(parent):
    try:
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)) / 'OmniFinder'
        folder.mkdir(parents=True, exist_ok=True)
        dialog = BatchDialog(parent, folder / 'pages.sqlite3')
        dialog.exec_()
        dialog.deleteLater()
    except (OSError, sqlite3.Error) as exc:
        QMessageBox.warning(parent, '本地任务库', str(exc))


class BatchDialog(QDialog):
    def __init__(self, parent, database):
        super().__init__(parent)
        self.store = Batch(database)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.running = False
        self.setWindowTitle('离线采集 · 本地网页任务库')
        self.resize(920, 560)
        self.setStyleSheet("""
            QDialog { background-color: #f4f6f9; }
            QLabel { color: #334155; font-size: 12.5px; }
            QPushButton {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 5px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #f1f5f9; border-color: #94a3b8; }
            QPushButton:disabled { color: #94a3b8; background-color: #f8fafc; border-color: #e2e8f0; }
            QListWidget, QPlainTextEdit {
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                padding: 6px;
                font-size: 12.5px;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        note = QLabel('仅解析所选 HTML，不执行脚本。路径和正文保存在本机，重新导入同一文件可对比变化。')
        note.setStyleSheet("color: #475569; background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 6px; padding: 8px 12px;")
        note.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        note.setToolTip(str(database))
        layout.addWidget(note)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        layout.addLayout(bar)
        self.buttons = []
        for idx, (label, slot) in enumerate([('导入 HTML', self.add), ('开始 / 继续', self.start), ('暂停', self.pause),
                            ('重试失败', self.retry), ('导出全部成功项 JSON', self.export)]):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
            if idx == 1:
                button.setStyleSheet("background-color: #2563eb; color: #ffffff; border: 1px solid #2563eb; border-radius: 6px; padding: 5px 14px; font-weight: 700;")
            button.clicked.connect(slot)
            bar.addWidget(button)
            self.buttons.append(button)
        bar.addStretch()
        self.status = QLabel()
        self.status.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        layout.addWidget(self.status)
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(8)
        self.files = QListWidget()
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        split.addWidget(self.files)
        split.addWidget(self.detail)
        split.setSizes([350, 550])
        layout.addWidget(split, 1)
        self.files.currentRowChanged.connect(self.preview)
        self.timer = QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.tick)
        self.refresh()

    def refresh(self):
        self.rows = self.store.summary()
        states = [r['state'] for r in self.rows]
        pos = self.files.currentRow()
        self.files.clear()
        names = {'pending': '待处理', 'failed': '失败', 'new': '新增', 'same': '未变', 'changed': '已更新'}
        for r in self.rows:
            name = names[r['change'] if r['state'] == 'done' else r['state']]
            self.files.addItem(f"{name}   {Path(r['path']).name}")
        if self.rows:
            self.files.setCurrentRow(max(0, pos))
        busy = self.running or self.future is not None
        for btn, enabled in zip(self.buttons, [not busy, not busy and 'pending' in states,
                self.running, not busy and 'failed' in states, not busy and 'done' in states]):
            btn.setEnabled(enabled)
        phase = '处理中' if self.running else ('正在暂停' if busy else '就绪')
        self.status.setText(f"{phase}   ·   总计 {len(states)}   成功 {states.count('done')}   待处理 {states.count('pending')}   失败 {states.count('failed')}")

    def preview(self, index):
        if index < 0:
            self.detail.clear()
            return
        row = self.rows[index]
        lines = [row['path'], row['error'] or '']
        if row['state'] == 'done':
            data = self.store.preview(row['path'])
            lines += [data['title'], data['author'], data['date'], '', data['body'][:30000]]
        self.detail.setPlainText('\n'.join(lines))

    def add(self):
        paths, _ = QFileDialog.getOpenFileNames(self, '选择已保存的网页', '', 'HTML (*.html *.htm)')
        if paths:
            self.enqueue(paths)

    def enqueue(self, paths):
        try:
            self.store.enqueue(paths)
            self.refresh()
        except sqlite3.Error as exc:
            QMessageBox.warning(self, '写入失败', str(exc))

    def retry(self):
        self.enqueue([r['path'] for r in self.rows if r['state'] == 'failed'])
        self.start()

    def start(self):
        self.running = True
        self.timer.start()
        self.refresh()

    def pause(self):
        self.running = False
        self.refresh()

    def tick(self):
        try:
            if self.future is not None:
                if not self.future.done():
                    return
                task, self.future = self.future, None
                try:
                    data = task.result()
                except Exception as exc:
                    self.store.finish(self.path, None, str(exc) or type(exc).__name__)
                else:
                    self.store.finish(self.path, data)
                self.refresh()
            self.path = self.store.next_path() if self.running else None
            if self.path:
                self.future = self.pool.submit(extract, self.path)
            else:
                self.running = False
                self.timer.stop()
                self.refresh()
        except sqlite3.Error as exc:
            self.running = False
            self.timer.stop()
            QMessageBox.warning(self, '本地任务库', str(exc))

    def export(self):
        filename, _ = QFileDialog.getSaveFileName(self, '导出（含本机路径和正文）', 'pages.json', 'JSON (*.json)')
        if filename:
            try:
                with open(filename, 'x', encoding='utf-8') as stream:
                    self.store.export(stream)
            except FileExistsError:
                QMessageBox.information(self, '未覆盖已有文件', '请另选新文件名。')
            except (OSError, sqlite3.Error) as exc:
                QMessageBox.warning(self, '导出失败', str(exc))

    def done(self, result):
        self.timer.stop()
        # A running extraction must finish before closing the SQLite connection.
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.store.db.close()
        super().done(result)
