"""Проверка схемы БД при запуске: таблицы и столбцы из словаря данных (приложение Б ТЗ).

Список получен из словаря данных; сервер сверяет его с information_schema и при расхождении пишет в журнал
понятное сообщение (нет таблицы — запуск прерывается, нет столбца — предупреждение в /health/ready).
"""
from typing import Dict, List, Optional

from sqlalchemy.engine import Connection

from ..core.config import EXPECTED_SCHEMA_VERSION
from . import sql as q

REQUIRED_COLUMNS: Dict[str, str] = {
    "api_cache": "id api_source_id cache_key request_url request_params response_body http_status status error_message size_bytes hit_count fetched_at expires_at last_hit_at",
    "api_request_log": "id api_source_id user_id request_url http_method http_status duration_ms from_cache attempt error_message created_at",
    "api_source": "id code name base_url auth_type api_key_encrypted user_agent timeout_sec retry_count retry_delay_ms rate_limit_per_sec cache_ttl_sec auto_sync_enabled sync_interval_min last_sync_at last_status docs_url is_enabled created_at updated_at",
    "app_setting": "id setting_key setting_value description updated_by updated_at",
    "audit_log": "id user_id action entity_type entity_id severity old_values new_values ip_address created_at",
    "category": "id name slug external_slug description sort_order",
    "city": "id name slug country_code timezone latitude longitude is_active",
    "data_template": "id owner_id name template_type entity_type file_format column_mapping delimiter encoding schedule_cron is_active created_at updated_at",
    "event": "id organizer_id venue_id category_id api_source_id external_id source_url source_fetched_at source_stale title description start_at end_at age_limit image_url status rating_avg rating_count views_count published_at created_at updated_at deleted_at deleted_by search_vector",
    "event_interest": "id event_id interest_id",
    "favorite": "id user_id event_id created_at",
    "import_job": "id user_id template_id job_type entity_type file_name file_format status progress_percent rows_total rows_ok rows_failed error_report options created_at started_at finished_at",
    "interest": "id category_id name slug",
    "notification": "id user_id notification_type title body event_id order_id is_read created_at read_at",
    "order_header": "id order_number user_id status total_amount payment_method expires_at created_at paid_at cancelled_at completed_at cancel_reason updated_at",
    "order_item": "id order_id ticket_type_id quantity unit_price",
    "order_creation_idempotency": "user_id key_hash fingerprint expires_at status_code response_body",
    "payment_idempotency": "user_id key_hash fingerprint expires_at status_code response_body",
    "recommendation": "id user_id event_id score reason generated_at expires_at is_dismissed",
    "review": "id user_id event_id rating content status moderated_by moderated_at reject_reason created_at updated_at deleted_at",
    "saved_filter": "id user_id name screen filter_params is_default created_at",
    "schema_migration": "id version name checksum applied_by applied_at execution_ms",
    "status_transition": "id entity_type from_status to_status required_role description",
    "subscription": "id user_id category_id interest_id venue_id organizer_id is_active notify_in_app created_at",
    "sync_operation": "id user_id client_uuid device_id entity_type entity_id operation payload client_updated_at status conflict_resolution error_message received_at processed_at",
    "two_factor_state": "user_id last_counter",
    "two_factor_challenge_used": "user_id jti expires_at",
    "ticket": "id order_item_id ticket_code holder_name seat_label status issued_at used_at",
    "ticket_type": "id event_id name description price quantity_total quantity_available sales_start_at sales_end_at max_per_order is_active created_at updated_at",
    "user_account": "id role_id city_id login email password_hash full_name phone birth_date locale notification_prefs two_factor_enabled two_factor_secret_enc is_active must_change_password failed_login_count locked_until last_login_at password_changed_at created_at updated_at deleted_at",
    "user_interest": "id user_id interest_id weight created_at",
    "user_role": "id code name description permissions is_assignable created_at",
    "user_session": "id user_id refresh_token_hash device_info ip_address created_at last_seen_at expires_at revoked_at revoked_reason",
    "venue": "id city_id api_source_id external_id name address latitude longitude capacity phone website_url description is_ready geocoded_at created_at updated_at deleted_at deleted_by",
}


CYRILLIC_LOCALE_ERROR = (
    "Локаль базы не поддерживает регистронезависимый поиск по кириллице: "
    "lower/upper/ILIKE работают некорректно. Нужна UTF-8 локаль с корректными правилами кириллицы; "
    "проверьте локаль и миграцию данных с администратором БД."
)


def check_cyrillic_locale(conn: Connection) -> bool:
    """Проверяет поведение локали БД, а не её название; проба включает букву Ё."""
    upper = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
    lower = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
    return bool(q.scalar(conn, """
        SELECT lower(CAST(:upper AS text)) = CAST(:lower AS text)
           AND upper(CAST(:lower AS text)) = CAST(:upper AS text)
           AND CAST(:upper AS text) ILIKE CAST(:lower AS text)
    """, {"upper": upper, "lower": lower}))


def check_schema(conn: Connection) -> Dict[str, object]:
    """Возвращает {"version": …, "errors": [...], "warnings": [...]}; errors — запуск невозможен."""
    version: Optional[str] = None
    errors: List[str] = []
    warnings: List[str] = []
    have: Dict[str, set] = {}
    for row in q.rows(conn, "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'afisha'"):
        have.setdefault(row["table_name"], set()).add(row["column_name"])
    if "schema_migration" in have:
        version = q.scalar(conn, "SELECT max(version) FROM schema_migration")
    else:
        errors.append("в схеме afisha нет таблицы schema_migration: БД не создана или создана не полностью")
    if version is not None and version < EXPECTED_SCHEMA_VERSION:
        errors.append("версия схемы БД %s ниже ожидаемой %s: примените миграции (db/tools/migrate.py up)" % (version, EXPECTED_SCHEMA_VERSION))
    for table, cols in REQUIRED_COLUMNS.items():
        if table not in have:
            errors.append("нет таблицы %s" % table)
            continue
        missing = [c for c in cols.split() if c not in have[table]]
        if missing:
            warnings.append("в таблице %s нет столбцов: %s" % (table, ", ".join(missing)))
    return {"version": version, "errors": errors, "warnings": warnings}
