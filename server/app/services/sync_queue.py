"""Очередь синхронизации на стороне клиента: приём пачки операций (метод 136), статусы своих операций (метод 138) и обработка
операций, поставленных на повтор (failed → pending).

Как принимается пачка (раздел «Транзакции», ТЗ). Каждая операция — отдельная транзакция: сначала запись в очередь
`INSERT … ON CONFLICT (client_uuid) DO NOTHING`, затем применение, затем статус — всё вместе, поэтому записи «принята, но не
обработана» не бывает, а ошибка одной операции не влияет на остальные. Идентификатор client_uuid уникален на всю таблицу, и это
даёт идемпотентность (ОФЛ-05, БП-32): повторная отправка находит прежнюю запись и возвращает её результат, изменение второй раз не
применяется. Если же client_uuid занят чужой операцией или той же, но с другим содержимым, ответ — отказ без записи в очередь.
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.engine import Connection

from ..core.deps import CurrentUser
from ..core.errors import ApiError, HTTP_TITLES
from ..core.pagination import PageParams, order_by, page_of, parse_choices
from ..db import sql as q
from ..db.session import run_tx
from ..schemas.sync import ENTITY_TYPES, PushIn, PushOperation, STATUSES
from . import audit, sync_apply
from .sync_apply import Op, Outcome

log = logging.getLogger("afisha.sync")

ACTOR_GONE = "Учётная запись автора недоступна для выполнения операции"
UUID_OF_OTHER = "Идентификатор операции уже использован: создайте для этой операции новый client_uuid"
UUID_REUSED = "Идентификатор операции уже использован для другой операции: создайте для этой операции новый client_uuid"

OPERATION_COLUMNS = ("s.id, s.client_uuid, s.device_id, s.entity_type, s.entity_id, s.operation, s.payload, s.client_updated_at, "
                     "s.status::text AS status, s.conflict_resolution, s.error_message, s.received_at, s.processed_at")
SORTS = {"received_at": "s.received_at", "client_updated_at": "s.client_updated_at", "processed_at": "s.processed_at", "id": "s.id"}


# ---------------------------------------------------------------- общее для всех путей обработки

def load_actor(conn: Connection, user_id: int, *, lock: bool = False) -> Optional[CurrentUser]:
    """Автор операции как «текущий пользователь» без HTTP-запроса и сеанса: роль и права берутся из БД в момент применения.
    Заблокированный или удалённый автор — None: его операции не применяются."""
    row = q.one(conn, """
        SELECT u.id, u.login, u.email, u.full_name, u.role_id, r.code AS role, r.permissions, u.city_id, u.is_active, u.deleted_at,
               u.must_change_password, u.two_factor_enabled
          FROM user_account u JOIN user_role r ON r.id = u.role_id WHERE u.id = :id
    """ + (" FOR SHARE OF u, r" if lock else ""), {"id": user_id})
    if (row is None or not row["is_active"] or row["deleted_at"] is not None or row["must_change_password"]
            or (row["role"] == "admin" and not row["two_factor_enabled"])):
        return None
    return CurrentUser(id=row["id"], login=row["login"], email=row["email"], full_name=row["full_name"], role=row["role"],
                       role_id=row["role_id"], permissions=row["permissions"] or {}, city_id=row["city_id"],
                       must_change_password=row["must_change_password"], two_factor_enabled=row["two_factor_enabled"], session_id=0)


def record(conn: Connection, operation_id: int, outcome: Outcome, resolution: Optional[str] = None) -> None:
    """Записывает результат применения в ту же транзакцию, где операция применена. Состояние объекта на сервере при конфликте
    сохраняется в payload под служебным ключом `_server` (риск Р-04 ТЗ): к решению администратора у него есть обе версии."""
    snapshot = q.jb(outcome.snapshot) if outcome.snapshot is not None else None
    q.execute(conn, """
        UPDATE sync_operation
           SET status = CAST(:status AS sync_status), entity_id = COALESCE(:entity_id, entity_id), error_message = :message,
               conflict_resolution = COALESCE(:resolution, conflict_resolution), processed_at = CURRENT_TIMESTAMP,
               payload = CASE WHEN CAST(:snapshot AS jsonb) IS NULL THEN payload
                              ELSE payload || jsonb_build_object('_server', CAST(:snapshot AS jsonb)) END
         WHERE id = :id
    """, {"status": outcome.status, "entity_id": outcome.entity_id, "message": outcome.message, "resolution": resolution,
          "snapshot": snapshot, "id": operation_id})


# ---------------------------------------------------------------- приём пачки (метод 136)

def _result(item: PushOperation, operation_id: Optional[int], outcome_status: str, entity_id: Optional[int], message: Optional[str],
            duplicate: bool = False) -> Dict[str, Any]:
    return {"client_uuid": item.client_uuid, "operation_id": operation_id, "status": outcome_status, "entity_id": entity_id,
            "message": message, "duplicate": duplicate}


def _accept(conn: Connection, user: CurrentUser, item: PushOperation, device_id: Optional[str]) -> Dict[str, Any]:
    """Одна операция пачки в своей транзакции: записать в очередь → применить → записать результат."""
    created = q.one(conn, """
        INSERT INTO sync_operation (user_id, client_uuid, device_id, entity_type, entity_id, operation, payload, client_updated_at)
        VALUES (:u, :uuid, :device, :type, :entity, :operation, CAST(:payload AS jsonb), :moment)
        ON CONFLICT (client_uuid) DO NOTHING RETURNING id
    """, {"u": user.id, "uuid": item.client_uuid, "device": device_id, "type": item.entity_type, "entity": item.entity_id,
          "operation": item.operation, "payload": q.jb(item.payload), "moment": item.client_updated_at})
    if created is None:
        return _duplicate(conn, user, item)
    op = Op(item.entity_type, item.operation, item.entity_id, item.payload, item.client_updated_at, user.id, created["id"])
    outcome = sync_apply.apply(conn, user, op)
    record(conn, created["id"], outcome)
    return _result(item, created["id"], outcome.status, outcome.entity_id, outcome.message)


def _duplicate(conn: Connection, user: CurrentUser, item: PushOperation) -> Dict[str, Any]:
    stored = q.one(conn, """
        SELECT id, user_id, status::text AS status, entity_type, operation, entity_id, payload, error_message
          FROM sync_operation WHERE client_uuid = :uuid
    """, {"uuid": item.client_uuid})
    if stored is None:
        # запись, из-за которой вставка была пропущена, откатилась в параллельной транзакции — пусть клиент отправит операцию ещё раз
        raise ApiError(503, "retry_later", HTTP_TITLES[503], "Повторите отправку", headers={"Retry-After": "1"})
    if stored["user_id"] != user.id:
        return _result(item, None, "failed", None, UUID_OF_OTHER)
    same = (stored["entity_type"] == item.entity_type and stored["operation"] == item.operation
            and (item.entity_id is None or stored["entity_id"] == item.entity_id)
            and sync_apply.clean(stored["payload"] or {}) == item.payload)
    if not same:
        return _result(item, None, "failed", None, UUID_REUSED)
    return _result(item, stored["id"], stored["status"], stored["entity_id"], stored["error_message"], duplicate=True)


def push(user: CurrentUser, body: PushIn) -> Dict[str, Any]:
    """Метод 136. Операции применяются по порядку, каждая в своей транзакции. Если посреди пачки случился сбой сервера (503),
    уже принятые операции остаются, а клиент повторяет всю пачку целиком: принятые вернутся как повторные."""
    results: List[Dict[str, Any]] = []
    for item in body.operations:
        results.append(run_tx(lambda conn, item=item: _accept(conn, user, item, body.device_id), user_id=user.id, ip=user.ip))
    summary = {"applied": 0, "conflict": 0, "failed": 0, "pending": 0, "discarded": 0, "duplicates": 0}
    for result in results:
        summary[result["status"]] += 1
        summary["duplicates"] += 1 if result["duplicate"] else 0

    def finish(conn: Connection) -> datetime:
        audit.write(conn, user.id, "sync", "sync_operation", None, "info", None,
                    {"device_id": body.device_id, "operations": len(results), **summary}, user.ip)
        return q.scalar(conn, "SELECT clock_timestamp()")

    server_time = run_tx(finish, user_id=user.id, ip=user.ip)
    return {"results": results, "summary": summary, "server_time": server_time}


# ---------------------------------------------------------------- мои операции (метод 138)

def my_operations(conn: Connection, user_id: int, params: PageParams, status: Optional[str], entity_type: Optional[str]) -> Dict[str, Any]:
    w = q.Where("s.user_id = :u")
    w.params["u"] = user_id
    statuses = parse_choices(status, STATUSES, "status")
    if statuses:
        w.add("s.status::text = ANY(CAST(%s AS text[]))" % w.param(statuses))
    types = parse_choices(entity_type, ENTITY_TYPES, "entity_type")
    if types:
        w.add("s.entity_type = ANY(CAST(%s AS text[]))" % w.param(types))
    order = order_by(params, SORTS, "s.received_at DESC, s.id DESC", "s.id DESC")
    total = q.scalar(conn, "SELECT count(*) FROM sync_operation s" + w.sql(), w.params)
    items = q.rows(conn, "SELECT %s FROM sync_operation s%s ORDER BY %s LIMIT %d OFFSET %d"
                   % (OPERATION_COLUMNS, w.sql(), order, params.page_size, params.offset), w.params)
    counts = q.one(conn, """
        SELECT count(*) FILTER (WHERE status = 'pending')::int AS pending, count(*) FILTER (WHERE status = 'conflict')::int AS conflict,
               count(*) FILTER (WHERE status = 'failed')::int AS failed
          FROM sync_operation WHERE user_id = :u
    """, {"u": user_id})
    page = page_of(items, total, params)
    page["counts"] = counts
    return page


# ---------------------------------------------------------------- операции, поставленные на повтор

def _process_one(conn: Connection) -> bool:
    """Берёт самую давнюю операцию в статусе pending (их ставит повтор failed → pending) и применяет её от имени автора.
    FOR UPDATE SKIP LOCKED: два работающих процесса не возьмут одну и ту же операцию."""
    row = q.one(conn, """
        SELECT id, user_id, entity_type, entity_id, operation, payload, client_updated_at FROM sync_operation
         WHERE status = 'pending' ORDER BY received_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
    """)
    if row is None:
        return False
    q.execute(conn, "SELECT set_config('afisha.user_id', :u, true)", {"u": str(row["user_id"])})   # изменения в аудите — на автора
    actor = load_actor(conn, row["user_id"], lock=True)
    if actor is None:
        outcome = Outcome("failed", row["entity_id"], ACTOR_GONE)
    else:
        outcome = sync_apply.apply(conn, actor, Op(row["entity_type"], row["operation"], row["entity_id"], row["payload"] or {},
                                                  row["client_updated_at"], row["user_id"], row["id"]))
    record(conn, row["id"], outcome)
    return True


def process_pending(limit: int = 20) -> int:
    """Обрабатывает операции в статусе pending (не больше `limit` за раз); каждая — в своей транзакции. Возвращает их число."""
    done = 0
    while done < limit and run_tx(_process_one):
        done += 1
    if done:
        log.info("Очередь синхронизации: обработано операций после повтора — %d", done)
    return done
