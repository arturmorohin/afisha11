"""Адрес клиента за обратным прокси."""
from typing import Optional


def last_forwarded(value: Optional[str]) -> Optional[str]:
    """Последний адрес из заголовка X-Forwarded-For.

    Его дописывает ближайший доверенный прокси: это адрес, с которого запрос пришёл к прокси. Все адреса левее клиент мог вписать
    сам. Если взять первый, то достаточно отправить «X-Forwarded-For: 10.0.0.1», чтобы выдать себя за адрес из списка
    AFISHA_ADMIN_ALLOWED_IPS или каждым запросом менять «свой» адрес и обходить ограничение частоты.
    Прокси, который заменяет заголовок целиком, даёт один адрес — результат тот же.
    """
    if not value:
        return None
    parts = [part.strip() for part in value.split(",") if part.strip()]
    return parts[-1] if parts else None
