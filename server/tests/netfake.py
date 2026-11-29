"""«Внешний сервер» для тестов без сети: транспорт клиента внешних API, который отвечает по правилам и запоминает вызовы.

Правила проверяются от новых к старым: первое, чьё условие (часть адреса запроса) входит в адрес, даёт ответ. Ответ — это
TransportResponse, исключение (оно возбуждается, как сбой передачи данных) или функция (адрес, параметры) → ответ/исключение.
"""
import json
from typing import Any, Callable, Dict, List, Mapping, Union

from app.integrations import http
from app.integrations.http import TransportResponse

Answer = Union[TransportResponse, Exception, Callable[[str, Mapping[str, Any]], Any]]


def ok(data: Any = None, status: int = 200) -> TransportResponse:
    return TransportResponse(status, json.dumps({"ok": True} if data is None else data).encode("utf-8"), {})


def fail(status: int = 500) -> TransportResponse:
    return TransportResponse(status, b"{}", {})


class FakeNet:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.slept: List[float] = []
        self.rules: List["tuple[str, Answer]"] = []
        self.default: Answer = ok()

    def when(self, part: str, answer: Answer) -> "FakeNet":
        """Запросы, в адресе которых есть `part`, получают `answer`."""
        self.rules.insert(0, (part, answer))
        return self

    def answer_for(self, url: str, params: Mapping[str, Any]) -> Any:
        answer = self.default
        for part, candidate in self.rules:
            if part in url:
                answer = candidate
                break
        return answer(url, params) if callable(answer) else answer

    def __call__(self, url: str, params: Mapping[str, Any], headers: Mapping[str, str], timeout: float) -> TransportResponse:
        self.calls.append({"url": url, "params": dict(params), "headers": dict(headers), "timeout": timeout})
        answer = self.answer_for(url, params)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def urls(self, part: str = "") -> List[str]:
        return [c["url"] for c in self.calls if part in c["url"]]

    def install(self) -> "FakeNet":
        http.reset()
        http.configure(transport=self, sleep=self.slept.append)
        return self
