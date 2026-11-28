"""Общие помощники испытаний синхронизации: построение операций очереди, отправка пачек, чтение записей очереди из БД."""
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from tests.conftest import call, db


def moment(minutes_ago: float = 0) -> str:
    """Момент времени клиента: сейчас минус столько-то минут (отрицательное число — в будущем)."""
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def op(entity_type: str, operation: str, payload: Optional[dict] = None, entity_id: Optional[int] = None, ago: float = 0,
       client_uuid: Optional[str] = None, when: Optional[str] = None) -> dict:
    """Операция очереди: ago — минут назад (время правки на компьютере клиента), when — готовая строка времени."""
    item = {"client_uuid": client_uuid or str(uuid.uuid4()), "entity_type": entity_type, "operation": operation,
            "payload": payload if payload is not None else {}, "client_updated_at": when or moment(ago)}
    if entity_id is not None:
        item["entity_id"] = entity_id
    return item


def push(client, user, *operations, device: str = "WS-TEST"):
    return call(client, "POST", "/sync/push", user, json={"device_id": device, "operations": list(operations)})


def push_one(client, user, item: dict) -> dict:
    """Отправляет одну операцию и возвращает её результат."""
    response = push(client, user, item)
    assert response.status_code == 200, response.text
    return response.json()["results"][0]


def stored(client_uuid: str) -> Optional[dict]:
    """Запись очереди по client_uuid (None, если её нет)."""
    row = db(lambda c: c.exec_driver_sql("""
        SELECT id, user_id, status::text, entity_type, operation, entity_id, error_message, conflict_resolution, payload, processed_at,
               client_updated_at, device_id
          FROM sync_operation WHERE client_uuid = %s""", (client_uuid,)).fetchone())
    if row is None:
        return None
    keys = ("id", "user_id", "status", "entity_type", "operation", "entity_id", "error_message", "conflict_resolution", "payload",
            "processed_at", "client_updated_at", "device_id")
    return dict(zip(keys, row))


def count(sql: str, *params) -> int:
    return db(lambda c: c.exec_driver_sql(sql, params).fetchone()[0])
