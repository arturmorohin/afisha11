"""Мелкие помощники для SQL: выборки в словари, условия WHERE, сборка INSERT/UPDATE по белому списку полей."""
import ipaddress
import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection

# Денежные поля выдаются строками с двумя знаками («4500.00»); прочие числа numeric — числами.
MONEY_KEYS = {
    "price", "unit_price", "total_amount", "amount", "revenue", "refund_amount", "line_total", "min_price",
    "max_price", "price_min", "price_max", "total_revenue", "revenue_total", "avg_check",
}


def convert(key: str, value: Any) -> Any:
    if isinstance(value, Decimal):
        return "%.2f" % value if key in MONEY_KEYS else float(value)
    if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return str(value)
    if isinstance(value, memoryview):
        return None
    if isinstance(value, bytes):
        return None
    return value


def _row(mapping: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: convert(k, v) for k, v in mapping.items()}


def rows(conn: Connection, sql: str, params: Optional[Mapping[str, Any]] = None) -> List[Dict[str, Any]]:
    return [_row(r) for r in conn.execute(text(sql), params or {}).mappings()]


def one(conn: Connection, sql: str, params: Optional[Mapping[str, Any]] = None) -> Optional[Dict[str, Any]]:
    r = conn.execute(text(sql), params or {}).mappings().first()
    return _row(r) if r is not None else None


def scalar(conn: Connection, sql: str, params: Optional[Mapping[str, Any]] = None) -> Any:
    return conn.execute(text(sql), params or {}).scalar()


def execute(conn: Connection, sql: str, params: Optional[Mapping[str, Any]] = None) -> int:
    return conn.execute(text(sql), params or {}).rowcount


def jb(value: Any) -> str:
    """Значение для параметра, приводимого к jsonb: CAST(:p AS jsonb)."""
    return json.dumps(value, ensure_ascii=False, default=_json_default)


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    raise TypeError("не сериализуется в JSON: %r" % (value,))


class Where:
    """Накопитель условий WHERE с именованными параметрами."""

    def __init__(self, *base: str):
        self.parts: List[str] = list(base)
        self.params: Dict[str, Any] = {}
        self.relevance: Optional[str] = None  # выражение релевантности текстового поиска для сортировки по умолчанию
        self._n = 0

    def add(self, cond: str, **params: Any) -> "Where":
        self.parts.append(cond)
        self.params.update(params)
        return self

    def param(self, value: Any, prefix: str = "p") -> str:
        """Регистрирует значение и возвращает имя параметра вида :p3."""
        self._n += 1
        name = "%s%d" % (prefix, self._n)
        self.params[name] = value
        return ":" + name

    def sql(self) -> str:
        return (" WHERE " + " AND ".join("(%s)" % p for p in self.parts)) if self.parts else ""


def ilike_pattern(value: str) -> str:
    """Шаблон для ILIKE с экранированием служебных символов."""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + escaped + "%"


def insert(conn: Connection, table: str, values: Mapping[str, Any], allowed: Iterable[str], returning: str = "id",
           json_cols: Sequence[str] = ()) -> Dict[str, Any]:
    """INSERT по белому списку полей; json_cols — поля jsonb. Имена полей берутся только из кода."""
    allowed_set = set(allowed)
    cols = [c for c in values if c in allowed_set]
    if not cols:
        raise ValueError("нет полей для вставки")
    placeholders = [("CAST(:%s AS jsonb)" % c) if c in json_cols else (":%s" % c) for c in cols]
    params = {c: (jb(values[c]) if c in json_cols and values[c] is not None else values[c]) for c in cols}
    sql = "INSERT INTO %s (%s) VALUES (%s) RETURNING %s" % (table, ", ".join(cols), ", ".join(placeholders), returning)
    return one(conn, sql, params) or {}


def update(conn: Connection, table: str, key: str, key_value: Any, values: Mapping[str, Any], allowed: Iterable[str],
           json_cols: Sequence[str] = (), returning: str = "*") -> Optional[Dict[str, Any]]:
    """UPDATE по белому списку полей; пустой набор — только чтение строки."""
    allowed_set = set(allowed)
    cols = [c for c in values if c in allowed_set]
    if not cols:
        return one(conn, "SELECT %s FROM %s WHERE %s = :k" % (returning, table, key), {"k": key_value})
    sets = [("%s = CAST(:v_%s AS jsonb)" if c in json_cols else "%s = :v_%s") % (c, c) for c in cols]
    params: Dict[str, Any] = {"v_" + c: (jb(values[c]) if c in json_cols and values[c] is not None else values[c]) for c in cols}
    params["k"] = key_value
    sql = "UPDATE %s SET %s WHERE %s = :k RETURNING %s" % (table, ", ".join(sets), key, returning)
    return one(conn, sql, params)
