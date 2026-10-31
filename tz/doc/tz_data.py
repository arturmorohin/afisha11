# -*- coding: utf-8 -*-
"""
Данные для ТЗ «Афиша 11». Всё, что можно взять из готовых частей проекта, берётся из них:
словарь данных и справочные данные БД, карта экранов и описания экранов прототипа, правила проверки полей, текст SRS.
Числа в тексте документа (таблиц, индексов, переходов, экранов) считаются здесь, а не пишутся руками.
"""
import ast
import json
import os
import re
import sys
from collections import Counter, OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))
TZ = os.path.dirname(HERE)
ROOT = os.path.dirname(TZ)
DB = os.path.join(ROOT, "db")
UX = os.path.join(ROOT, "ux")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
for p in (os.path.join(UX, "prototype"), os.path.join(UX, "doc"), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

# ------------------------------------------------------------------------------------------------ словарь данных БД
DD = json.load(open(os.path.join(DB, "out", "data_dictionary.json"), encoding="utf-8"))
DDT = OrderedDict((t["table"], t) for t in DD)
MODULES = OrderedDict()
for _t in DD:
    MODULES.setdefault(_t["module"], _t["module_name"])
N_TABLES = len(DD)
N_COLUMNS = sum(len(t["columns"]) for t in DD)
N_INDEXES = sum(len(t["indexes"]) for t in DD)
N_CHECKS = sum(len(t["checks"]) for t in DD)
N_FK = sum(len(t["fks"]) for t in DD)
FK_ACTIONS = Counter(fk["on_delete"].upper() for t in DD for fk in t["fks"])


def fk_summary():
    order = ["CASCADE", "SET NULL", "RESTRICT", "NO ACTION"]
    return ", ".join(f"{FK_ACTIONS[k]} — {k}" for k in order if FK_ACTIONS.get(k))


# ------------------------------------------------------------------------------------------------ SRS
SRS_PATH = os.path.join(TZ, "src", "SRS.txt")
SRS_GROUPS = OrderedDict()
SRS = OrderedDict()          # "1.1" -> dict(num, name, min, rec, group)


def _load_srs():
    group = None
    for line in open(SRS_PATH, encoding="utf-8").read().splitlines():
        m = re.match(r"^([1-5])\. (.+)$", line)
        if m and "\t" not in line:
            group = m.group(1)
            SRS_GROUPS[group] = m.group(2)
            continue
        m = re.match(r"^([1-5]\.\d+)\t([^\t]*)\t([^\t]*)\t(.*)$", line)
        if m:
            SRS[m.group(1)] = dict(num=m.group(1), name=m.group(2).strip(), min=m.group(3).strip(), rec=m.group(4).strip(), group=group)


_load_srs()
assert len(SRS) == 48, len(SRS)


# ------------------------------------------------------------------------------------------------ номера снимков экранов (папка screens)
_MANIFEST = json.load(open(os.path.join(UX, "screens", "manifest.json"), encoding="utf-8"))


def shots(*codes):
    """Номера основных снимков экранов в формате «055–059, 062» (только серия 001–083: светлая тема, все экраны и состояния)."""
    nums = [i for i, x in enumerate(_MANIFEST, 1) if x["code"] in codes and i <= 83]
    out, start, prev = [], None, None
    for n in nums:
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append((start, prev))
            start = prev = n
    if start is not None:
        out.append((start, prev))
    return ", ".join(f"{a:03d}" if a == b else f"{a:03d}–{b:03d}" for a, b in out)

# ------------------------------------------------------------------------------------------------ экраны и маршруты
from app import navmap                                                  # noqa: E402
from screen_docs import S as SCREEN_DOCS                                # noqa: E402

ROUTES = list(navmap.ROUTES)
ROUTE_BY_CODE = {r["code"]: r for r in ROUTES}
N_ROUTES = len(ROUTES)
N_TRANSITIONS = len(navmap.TRANSITIONS)
ROLES = list(navmap.ROLES)                                              # (id, название, описание)
ROLE_NAME = {r[0]: r[1] for r in ROLES}
HOTKEYS = list(navmap.HOTKEYS)
SCENARIOS = list(navmap.SCENARIOS)

# ------------------------------------------------------------------------------------------------ правила проверки полей (из документа UX)


def validation_rules():
    src = open(os.path.join(UX, "doc", "ux_ch_e.py"), encoding="utf-8").read()
    out = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "rule" and len(node.args) == 4:
            vals = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if len(vals) == 4:
                out.append(vals)
    out.sort(key=lambda r: ((r[0].split(",")[0].strip() if r[0].startswith("F") else "Z"), ))
    return out


# ------------------------------------------------------------------------------------------------ справочные данные V010
_V010 = open(os.path.join(DB, "src", "V010_reference_data.up.sql"), encoding="utf-8").read()


def transitions():
    """28 переходов статусов из V010: (id, сущность, из, в, роль, описание)."""
    i = _V010.index("INSERT INTO status_transition")
    rows = []
    for line in _V010[i:].splitlines()[1:]:
        m = re.match(r"^\((\d+), '(\w+)', '(\w+)', '(\w+)', (NULL|'\w+'), '(.*)'\)[,;]?$", line)
        if m:
            role = None if m.group(5) == "NULL" else m.group(5).strip("'")
            rows.append((int(m.group(1)), m.group(2), m.group(3), m.group(4), role, m.group(6).replace("''", "'")))
        elif rows and line.strip() == "":
            break
    return rows


def app_settings():
    """14 настроек приложения из V010: (ключ, значение, описание)."""
    i = _V010.index("INSERT INTO app_setting")
    rows = []
    for line in _V010[i:].splitlines()[1:]:
        m = re.match(r"^\((\d+), '([\w.]+)', '(.*?)', '(.*)'\)[,;]?$", line)
        if m:
            rows.append((m.group(2), m.group(3), m.group(4)))
        elif rows and (line.startswith("ON CONFLICT") or line.strip() == ""):
            break
    return rows


# границы значений настроек (те же, что в экране F42)
SETTING_BOUNDS = {
    "order_reservation_minutes": "5–60", "refund_deadline_hours": "0–168", "recommendation_ttl_min": "5–1440",
    "max_login_attempts": "3–10", "login_lock_minutes": "5–120", "audit_retention_days": "30–3650", "api_cache_keep_days": "1–90",
    "default_page_size": "6–50", "ui.default_locale": "ru | en", "ui.toast_autohide_sec": "2–30", "max_tickets_per_order": "1–20",
    "trash_keep_days": "1–365", "api_cache_default_ttl_min": "5–43200", "notification_defaults": "объект: new_event, order, review, system",
}
SETTING_WHERE = {
    "order_reservation_minutes": "fn_create_order (expires_at), fn_expire_orders", "refund_deadline_hours": "fn_cancel_order",
    "recommendation_ttl_min": "fn_refresh_recommendations", "max_login_attempts": "fn_register_login_attempt",
    "login_lock_minutes": "fn_register_login_attempt", "audit_retention_days": "fn_purge_audit (запуск владельцем схемы)",
    "api_cache_keep_days": "fn_purge_api_cache (fn_run_maintenance)", "default_page_size": "клиент и API (размер страницы по умолчанию)",
    "ui.default_locale": "клиент (язык нового пользователя)", "ui.toast_autohide_sec": "клиент (время показа toast)",
    "max_tickets_per_order": "fn_create_order", "trash_keep_days": "fn_purge_trash (fn_run_maintenance)",
    "api_cache_default_ttl_min": "создание источника API (admin)", "notification_defaults": "регистрация (user_account.notification_prefs)",
}

# ------------------------------------------------------------------------------------------------ коды ошибок БД → HTTP
ERRORS = [
    ("UA001", "409", "Недостаточно билетов выбранного типа", "fn_create_order"),
    ("UA002", "404", "Тип билета не найден или мероприятие недоступно для покупки (не опубликовано, удалено, завершено, тип не активен)", "fn_create_order"),
    ("UA003", "409", "Продажа этого типа билетов сейчас не ведётся (вне окна продаж)", "fn_create_order"),
    ("UA004", "422", "Недопустимое количество: меньше 1, больше max_per_order типа или больше max_tickets_per_order в заказе", "fn_create_order"),
    ("UA005", "409", "Площадка не готова к проведению мероприятия (venue.is_ready = false)", "fn_create_order"),
    ("UA006", "404 / 409", "Заказ не найден (404) либо его статус не допускает операцию: оплата не нового заказа, отмена завершённого (409)", "fn_pay_order, fn_cancel_order"),
    ("UA007", "409", "Время резерва заказа истекло", "fn_pay_order"),
    ("UA008", "409", "Возврат невозможен: до начала мероприятия меньше refund_deadline_hours часов", "fn_cancel_order"),
    ("UA009", "422", "Пустая корзина или билеты разных мероприятий в одном заказе", "fn_create_order"),
    ("UA010", "409", "Недопустимый переход статуса: пары «из → в» нет в таблице status_transition", "fn_check_status_transition"),
    ("UA011", "403", "Возрастное ограничение мероприятия выше возраста покупателя", "fn_create_order"),
    ("UA020", "403", "Отзыв может оставить только покупатель билета", "fn_review_check_purchase"),
    ("UA021", "409", "Отзыв можно оставить только после начала мероприятия", "fn_review_check_purchase"),
    ("UA030", "403", "Журнал аудита нельзя изменять или удалять", "fn_audit_protect"),
    ("UA040", "403", "Пользователь заблокирован или не найден", "fn_create_order"),
    ("UA050", "409", "Мероприятие с активными заказами нельзя снять с публикации или удалить", "fn_event_before_write"),
    ("23505", "409", "Нарушение уникальности: логин, e-mail, повторное избранное, повторный отзыв и т. п.", "UNIQUE"),
    ("23503", "409", "Нарушение внешнего ключа: запись используется другими или не существует", "FOREIGN KEY"),
    ("23514", "422", "Нарушение CHECK-ограничения: значение вне допустимого диапазона или формата", "CHECK"),
    ("40001, 40P01", "503", "Сбой сериализации или взаимная блокировка: сервер повторяет транзакцию до 3 раз", "транзакции"),
    ("—", "402", "Платёжный шлюз отклонил платёж (код payment_declined); заказ остаётся в статусе «Новый»", "шлюз-заглушка"),
]

# ------------------------------------------------------------------------------------------------ соответствие имён: прототип → БД
MOCK_MAP = [
    # (сущность прототипа, поле прототипа, таблица БД, столбец БД / правило преобразования)
    ("users", "id, login, email, full_name", "user_account", "id, login, email, full_name — совпадают"),
    ("users", "role", "user_account", "role_id → user_role.code (guest, user, organizer, moderator, admin)"),
    ("users", "status (active / blocked)", "user_account", "is_active; удалённые — deleted_at IS NOT NULL"),
    ("users", "city_id", "user_account", "city_id"),
    ("users", "created_at, last_login", "user_account", "created_at, last_login_at"),
    ("users", "twofa", "user_account", "two_factor_enabled (секрет — two_factor_secret_enc)"),
    ("users", "must_change_password", "user_account", "must_change_password"),
    ("users", "interests", "user_interest", "строки (user_id, interest_id, weight)"),
    ("users", "organizer_id", "user_account", "id организатора = user_account.id (event.organizer_id)"),
    ("users", "notify", "user_account", "notification_prefs (JSONB: new_event, order, review, system)"),
    ("events", "title, description, category_id, venue_id", "event", "title, description, category_id, venue_id"),
    ("events", "starts_at, ends_at", "event", "start_at, end_at"),
    ("events", "age", "event", "age_limit (0, 6, 12, 16, 18)"),
    ("events", "status", "event", "status (event_status: draft, published, finished, cancelled)"),
    ("events", "source, source_url, source_updated", "event", "api_source_id + external_id, source_url, updated_at"),
    ("events", "rating, reviews_n", "event", "rating_avg, rating_count"),
    ("events", "deleted_at", "event", "deleted_at, deleted_by"),
    ("events", "types", "ticket_type", "строки (event_id, name, price, quantity_total, quantity_available, max_per_order)"),
    ("events", "interests", "event_interest", "строки (event_id, interest_id)"),
    ("venues", "id, name, city_id, address, capacity", "venue", "id, name, city_id, address, capacity"),
    ("venues", "lat, lon", "venue", "latitude, longitude"),
    ("orders", "id, user_id, status, total", "order_header", "id, user_id, status (order_status), total_amount; номер заказа — order_number"),
    ("orders", "items", "order_item", "строки (order_id, ticket_type_id, quantity, unit_price)"),
    ("orders", "reserve_until, paid_at, payment_method", "order_header", "expires_at, paid_at, payment_method (card, sbp, wallet)"),
    ("tickets", "code, status, price, type_id, type_name", "ticket", "ticket_code, status (valid, used, cancelled); тип и цена — через order_item и ticket_type"),
    ("reviews", "text, rating, status, reason", "review", "content, rating, status (review_status), reject_reason"),
    ("reviews", "moderator_id, moderated_at", "review", "moderated_by, moderated_at"),
    ("notifications", "type, title, text, read, ref", "notification", "notification_type, title, body, is_read, event_id / order_id"),
    ("favorites", "(user_id, event_id)", "favorite", "user_id, event_id (уникальная пара)"),
    ("subscriptions", "kind, target_id, active", "subscription", "ровно одно из category_id, interest_id, venue_id, organizer_id; is_active"),
    ("saved_filters", "name, screen, params", "saved_filter", "name, screen, filter_params (JSONB), is_default"),
    ("templates", "name, kind, format, encoding, delimiter, schedule, mapping", "data_template",
     "name, template_type, file_format, encoding, delimiter, schedule_cron, column_mapping (JSONB)"),
    ("queue", "entity, action, payload, status, client, server", "sync_operation", "entity_type, operation, payload, status, client_updated_at, entity_id"),
    ("cache", "key, source, size_kb, records, fetched, ttl, status", "api_cache", "cache_key, api_source_id, size_bytes, fetched_at, expires_at, status"),
    ("api_sources", "name, url, auth, key, timeout, retries, rps, ttl, auto, interval, enabled", "api_source",
     "code/name, base_url, auth_type, api_key_encrypted, timeout_sec, retry_count, rate_limit_per_sec, cache_ttl_sec, auto_sync_enabled, sync_interval_min, is_enabled"),
    ("api_log", "ts, url, status, ms, cached", "api_request_log", "created_at, request_url, http_status, duration_ms, from_cache"),
    ("audit", "ts, user, action, entity, entity_id, before, after", "audit_log", "created_at, user_id, action, entity_type, entity_id, old_values, new_values"),
    ("sessions", "device, ip, started, revoked_at", "user_session", "device_info, ip_address, created_at, revoked_at"),
    ("settings", "reserve_minutes, refund_hours, reco_ttl_min, max_attempts, lockout_min, audit_keep_days, cache_ttl_min, page_size",
     "app_setting", "order_reservation_minutes, refund_deadline_hours, recommendation_ttl_min, max_login_attempts, login_lock_minutes, "
     "audit_retention_days, api_cache_default_ttl_min, default_page_size"),
]


if __name__ == "__main__":
    print("таблиц", N_TABLES, "столбцов", N_COLUMNS, "индексов", N_INDEXES, "CHECK", N_CHECKS, "FK", N_FK, fk_summary())
    print("SRS пунктов", len(SRS), {g: sum(1 for x in SRS.values() if x["group"] == g) for g in SRS_GROUPS})
    print("экранов", N_ROUTES, "переходов", N_TRANSITIONS, "горячих клавиш", len(HOTKEYS), "сценариев", len(SCENARIOS))
    print("правил проверки", len(validation_rules()), "переходов статусов", len(transitions()), "настроек", len(app_settings()))
