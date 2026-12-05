#!/usr/bin/python3
import importlib
from pathlib import Path
import subprocess
import sys

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtWidgets import (QApplication, QFileDialog, QFormLayout, QHBoxLayout,
                             QLabel, QMessageBox, QPlainTextEdit, QPushButton,
                             QSpinBox, QWidget)

sys.path.insert(0, str(Path(__file__).resolve().parent / 'lib'))
pdf = importlib.import_module('pdf-core')
ai = importlib.import_module('ai-integration')


class Job(QThread):
    result = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action

    def run(self):
        try:
            self.result.emit(self.action())
        except Exception as error:
            self.failed.emit(str(error))


class Assistant(QWidget):
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.job = None
        self.selection = None
        self.setWindowTitle('Papyrus · PDF 文档助手')
        self.resize(540, 440)
        form = QFormLayout(self)
        form.addRow('文件', self.filename(path))
        self.first, self.last = QSpinBox(), QSpinBox()
        for spin in (self.first, self.last):
            spin.setRange(1, 999999)
            spin.valueChanged.connect(self.invalidate)
        self.first.valueChanged.connect(self.last.setMinimum)
        controls = QHBoxLayout()
        for widget in (self.first, QLabel('至'), self.last):
            controls.addWidget(widget)
        form.addRow('页码', controls)
        self.output = QPlainTextEdit()
        form.addRow(self.output)
        for title, callback in [('提取所选页文字', self.extract), ('生成摘要', lambda: self.ask(False)),
                                ('生成批注草稿', lambda: self.ask(True)), ('另存批注副本', self.save)]:
            button = QPushButton(title)
            button.clicked.connect(callback)
            form.addRow(button)
            if title == '另存批注副本':
                self.save_button = button
        self.invalidate()

    @staticmethod
    def filename(path):
        from PyQt5.QtCore import Qt
        label = QLabel()
        label.setTextFormat(Qt.PlainText)
        label.setText(path.name)
        return label

    def invalidate(self):
        self.selection = None
        self.save_button.setEnabled(False)
        self.output.clear()

    def work(self, action, done):
        self.setEnabled(False)
        self.job = Job(action, self)
        self.job.result.connect(done)
        self.job.failed.connect(lambda message: QMessageBox.warning(self, '操作未完成', message))
        self.job.finished.connect(lambda: self.setEnabled(True))
        self.job.finished.connect(self.job.deleteLater)
        self.job.finished.connect(lambda: setattr(self, 'job', None))
        self.job.start()

    def closeEvent(self, event):
        if self.job is not None:
            event.ignore()
        else:
            event.accept()

    def extract(self):
        self.invalidate()
        first, last = self.first.value(), self.last.value()
        self.work(lambda: pdf.excerpt(self.path, first, last), lambda pair: self.output.setPlainText(pair[0]))

    def ask(self, annotation):
        first, last = self.first.value(), self.last.value()
        from workbench.sca import desktop_ai_target
        provider = desktop_ai_target()
        target = "当前机器上的模型（不回退到云端）" if provider == "本机模型" else "Scallion 主站"
        if QMessageBox.question(self, f'发送给 {provider}？', f'发送第 {first} 至 {last} 页的文字？只发送所选页段的文字给{target}。') != QMessageBox.Yes:
            return
        self.invalidate()

        def generate():
            text, revision = pdf.excerpt(self.path, first, last)
            return ai.ask_ai(text, annotation), revision

        def show(pair):
            self.output.setPlainText(pair[0])
            if annotation:
                self.selection = first, pair[1]
                self.save_button.setEnabled(True)

        self.work(generate, show)

    def save(self):
        target, _ = QFileDialog.getSaveFileName(self, '另存批注副本', str(self.path.with_name(self.path.stem + '-批注.pdf')), 'PDF (*.pdf)')
        if target and self.selection:
            page, revision = self.selection
            note = self.output.toPlainText()
            self.work(lambda: pdf.save_note(self.path, target, page, note, revision),
                      lambda _: QMessageBox.information(self, '已保存', target))


def main():
    app = QApplication(sys.argv)
    name = sys.argv[1] if len(sys.argv) == 2 else QFileDialog.getOpenFileName(None, '打开 PDF', '', 'PDF (*.pdf)')[0]
    if not name:
        return 0
    try:
        path = ai.approve_read(name)
        window = Assistant(path)
        window.show()
        subprocess.Popen(['okular', str(path)])
    except Exception as error:
        QMessageBox.critical(None, '无法打开 PDF', str(error))
        return 1
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())
