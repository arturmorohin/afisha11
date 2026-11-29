"""Шлюз оплаты (раздел 3 ТЗ, AFISHA_PAYMENT_MODE): имитация без реальной платёжной системы.

Сервер никогда не получает номер карты: клиент передаёт токен шлюза (`tok_…`), а заглушка по токену решает исход.
Токены заглушки:
  tok_test_ok            — платёж проходит;
  …_declined, …_fail     — отказ (HTTP 402, код payment_declined), тестовая карта 4000 0000 0000 0002 даёт токен
                           tok_test_declined;
  …_unavailable          — шлюз недоступен (HTTP 503).
Любой другой правильно составленный токен считается успешным. Интерфейс `Gateway` выделен, чтобы замена заглушки на
настоящий шлюз не затрагивала остальной код. Вызов шлюза выполняется под блокировкой строки заказа: заказ нельзя
одновременно отменить или оплатить дважды.
"""
import hashlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from ..core.context import get_settings
from ..core.errors import ApiError, HTTP_TITLES


@dataclass(frozen=True)
class PaymentResult:
    ok: bool
    reference: Optional[str] = None
    reason: Optional[str] = None


class Gateway:
    """Интерфейс платёжного шлюза."""

    def charge(self, amount: Decimal, method: str, token: str, order_number: str) -> PaymentResult:  # pragma: no cover
        raise NotImplementedError


class StubGateway(Gateway):
    def charge(self, amount: Decimal, method: str, token: str, order_number: str) -> PaymentResult:
        low = token.lower()
        if low.endswith("_unavailable"):
            raise ApiError(503, "payment_unavailable", HTTP_TITLES[503], "Платёжный шлюз временно недоступен, повторите попытку",
                           headers={"Retry-After": "5"})
        if low.endswith("_declined") or low.endswith("_fail"):
            return PaymentResult(False, reason="declined")
        digest = hashlib.sha256(("%s|%s|%s" % (order_number, token, amount)).encode("utf-8")).hexdigest()[:12]
        return PaymentResult(True, reference="stub-" + digest)


_gateway: Gateway = StubGateway()


def set_gateway(gateway: Gateway) -> None:
    """Подмена шлюза (тесты, будущее подключение реальной системы)."""
    global _gateway
    _gateway = gateway


def charge(amount: Decimal, method: str, token: str, order_number: str) -> PaymentResult:
    mode = get_settings().payment_mode
    if mode == "off":
        raise ApiError(503, "payment_disabled", HTTP_TITLES[503], "Оплата отключена администратором (AFISHA_PAYMENT_MODE=off)")
    return _gateway.charge(amount, method, token, order_number)
