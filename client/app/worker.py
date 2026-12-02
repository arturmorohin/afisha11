"""Запросы вне GUI-потока; отмена подавляет доставку результата."""
import threading
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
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



class Delivery(QObject):
    """Приёмник создаётся в GUI-потоке; Qt доставляет сигналы через очередь."""
    def __init__(self, success, failure, finished, cancelled):
        super().__init__()
        self.success, self.failure, self.finished = success, failure, finished
        self.cancelled = cancelled

    @Slot(object)
    def deliver_result(self, result):
        if not self.cancelled.is_set():
            self.success(result)

    @Slot(object)
    def deliver_error(self, error):
        if not self.cancelled.is_set():
            self.failure(error)

    @Slot()
    def deliver_finished(self):
        if self.finished:
            self.finished()


def start(call, success, failure, finished=None):
    task = Task(call)
    task.delivery = Delivery(success, failure, finished, task.cancelled)
    task.signals.result.connect(task.delivery.deliver_result)
    task.signals.error.connect(task.delivery.deliver_error)
    task.signals.finished.connect(task.delivery.deliver_finished)
    QThreadPool.globalInstance().start(task)
    return task
