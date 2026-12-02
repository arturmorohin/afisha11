"""Запросы вне GUI-потока; отмена подавляет доставку результата."""
import threading
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from .api import Problem


class Signals(QObject):
    result = Signal(object)
    error = Signal(object)
    finished = Signal()


class Task(QRunnable):
    def __init__(self, call):
        super().__init__()
        self.call = call
        self.signals = Signals()
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()

    def run(self):
        if not self.cancelled.is_set():
            try:
                result = self.call()
                if not self.cancelled.is_set():
                    self.signals.result.emit(result)
            except Problem as exc:
                if not self.cancelled.is_set():
                    self.signals.error.emit(exc)
            except Exception:
                if not self.cancelled.is_set():
                    self.signals.error.emit(Problem(title='Ошибка клиента', detail='Не удалось выполнить действие.'))
        self.signals.finished.emit()


def start(call, success, failure, finished=None):
    task = Task(call)
    task.signals.result.connect(success)
    task.signals.error.connect(failure)
    if finished:
        task.signals.finished.connect(finished)
    QThreadPool.globalInstance().start(task)
    return task
