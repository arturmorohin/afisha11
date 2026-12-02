# -*- coding: utf-8 -*-
"""
Генератор SQL из spec.py.
Результат (папка out/):
  migrations/Vxxx__name.up.sql / .down.sql
  afisha11_schema_full.sql        — все up-миграции одним файлом
  data_dictionary.json            — словарь данных для ТЗ
Запуск: python build_db.py
"""
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import spec  # noqa
import v018_policy

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
OUT = os.path.join(HERE, "out")
MIG = os.path.join(OUT, "migrations")

RESERVED = {"user", "order", "table", "group", "select", "from", "where", "grant", "check", "column", "default",
            "end", "limit", "offset", "primary", "references", "unique", "all", "analyse", "both", "case", "cast",
            "desc", "asc", "do", "else", "for", "foreign", "having", "in", "into", "leading", "not", "null", "on",
            "only", "or", "placing", "returning", "some", "symmetric", "then", "to", "trailing", "union", "using",
            "when", "with", "window", "array", "as", "create", "current_user", "distinct", "false", "true", "fetch"}


def q(s):
    return s.replace("'", "''")


def render_table(t):
    lines = []
    for c in t.cols:
        lines.append("    " + c.ddl())
    for name, sql in t.cons:
        lines.append(f"    CONSTRAINT {name} {sql}")
    body = ",\n".join(lines)
    return f"CREATE TABLE {t.name} (\n{body}\n);"


def render_indexes(t):
    out = []
    for name, uniq, rest in t.idx:
        out.append(f"CREATE {'UNIQUE ' if uniq else ''}INDEX {name} ON {t.name} {rest};")
    return out


def render_comments(t):
    out = [f"COMMENT ON TABLE {t.name} IS '{q(t.comment)}';"]
    for c in t.cols:
        out.append(f"COMMENT ON COLUMN {t.name}.{c.name} IS '{q(c.comment)}';")
    return out


def lint():
    errs = []
    names = set()
    for t in spec.all_tables():
        if t.name in RESERVED:
            errs.append(f"зарезервированное имя таблицы {t.name}")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", t.name) or len(t.name) > 60:
            errs.append(f"имя таблицы {t.name}")
        if not any(c.name == "id" for c in t.cols):
            errs.append(f"{t.name}: нет поля id")
        for c in t.cols:
            if c.name in RESERVED or not re.fullmatch(r"[a-z][a-z0-9_]*", c.name) or len(c.name) > 60:
                errs.append(f"{t.name}.{c.name}: недопустимое имя поля")
            if not c.comment:
                errs.append(f"{t.name}.{c.name}: нет комментария")
        for n, sql in t.cons:
            pref = n.split("_")[0]
            if pref not in ("pk", "fk", "chk", "uniq"):
                errs.append(f"{t.name}: префикс ограничения {n}")
            if len(n) > 60 or n in names:
                errs.append(f"{t.name}: имя ограничения {n} (длина/дубликат)")
            names.add(n)
            if pref == "fk":
                m = re.search(r"FOREIGN KEY \((\w+)\) REFERENCES (\w+)", sql)
                col = next((c for c in t.cols if c.name == m.group(1)), None)
                if col is None:
                    errs.append(f"{n}: нет колонки {m.group(1)}")
        for n, uniq, rest in t.idx:
            pref = n.split("_")[0]
            if pref not in ("idx", "uniq", "ft", "sp"):
                errs.append(f"{t.name}: префикс индекса {n}")
            if uniq != n.startswith("uniq_"):
                errs.append(f"{n}: unique-флаг не соответствует префиксу")
            if len(n) > 60 or n in names:
                errs.append(f"индекс {n} (длина/дубликат)")
            names.add(n)
    return errs


def fk_info(t):
    res = {}
    for n, sql in t.cons:
        m = re.search(r"FOREIGN KEY \((\w+)\) REFERENCES (\w+) \((\w+)\)( ON DELETE ([A-Z ]+))?", sql)
        if m:
            res[m.group(1)] = (m.group(2), (m.group(5) or "NO ACTION").strip())
    return res


def dictionary():
    out = []
    for mod, mname, tables in [("V000", "migrations", [spec.MIGRATION_TABLE])] + spec.MODULES:
        for t in tables:
            fks = fk_info(t)
            uniq_cols = set()
            for n, u, rest in t.idx:
                m = re.fullmatch(r"\((\w+)\)", rest)
                if u and m:
                    uniq_cols.add(m.group(1))
            cols = []
            for c in t.cols:
                key = []
                if c.pk:
                    key.append("PK")
                if c.name in fks:
                    key.append(f"FK → {fks[c.name][0]}")
                if c.name in uniq_cols:
                    key.append("UQ")
                d = c.default
                typ = c.typ
                if typ.startswith("BIGINT GENERATED"):
                    typ = "BIGINT (IDENTITY)"
                if typ.startswith("tsvector"):
                    typ = "TSVECTOR (generated)"
                cols.append(dict(name=c.name, type=typ.replace("TIMESTAMP WITH TIME ZONE", "TIMESTAMPTZ"),
                                 null=c.null, key=", ".join(key), default=d or "",
                                 comment=c.comment, secret=c.secret))
            if t.name == "event":
                cols.extend([
                    dict(name="source_fetched_at", type="TIMESTAMPTZ", null=True, key="", default="", comment="Время получения ответа поставщика; NULL если неизвестно", secret=False),
                    dict(name="source_stale", type="BOOLEAN", null=True, key="", default="", comment="Устаревание сведений источника; NULL если неизвестно", secret=False),
                ])
            out.append(dict(table=t.name, module=mod, module_name=mname, comment=t.comment, columns=cols,
                            fks=[dict(column=k, ref=v[0], on_delete=v[1]) for k, v in fks.items()],
                            checks=[dict(name=n, sql=s) for n, s in t.cons if n.startswith("chk_")],
                            indexes=[dict(name=n, unique=u, rest=r) for n, u, r in t.idx]))
    return out


def header(mig, name, kind):
    return (f"-- Афиша 11 · миграция {mig} «{name}» · {kind}\n"
            f"-- СУБД: PostgreSQL 15+. Все объекты создаются в схеме afisha (search_path = afisha, public).\n\n")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def read_src(name):
    with open(os.path.join(SRC, name), encoding="utf-8") as f:
        return f.read()


def build():
    errs = lint()
    if errs:
        print("ОШИБКИ СТАНДАРТА ИМЕНОВАНИЯ:")
        for e in errs:
            print("  -", e)
        sys.exit(1)
    migrations = []   # (version, name, up, down)

    # ---- V000
    up = header("V000", "init_schema", "up")
    up += "CREATE SCHEMA IF NOT EXISTS afisha;\nSET search_path = afisha, public;\n\n"
    up += render_table(spec.MIGRATION_TABLE).replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS") + "\n"
    up += "\n".join(render_indexes(spec.MIGRATION_TABLE)).replace("INDEX", "INDEX IF NOT EXISTS") + "\n"
    up += "\n".join(render_comments(spec.MIGRATION_TABLE)) + "\n"
    down = header("V000", "init_schema", "down") + "DROP SCHEMA IF EXISTS afisha CASCADE;\n"
    migrations.append(("V000", "init_schema", up, down))

    # ---- V001..V006
    for i, (ver, name, tables) in enumerate(spec.MODULES):
        up = header(ver, name, "up") + "SET search_path = afisha, public;\n\n"
        if ver == "V001":
            for en, vals, cm in spec.ENUMS:
                up += f"CREATE TYPE {en} AS ENUM ({', '.join(repr(v) for v in vals)});\n"
                up += f"COMMENT ON TYPE {en} IS '{q(cm)}';\n"
            up += "\n"
        if ver == "V003":
            for sn, opt, cm in spec.SEQUENCES:
                up += f"CREATE SEQUENCE {sn} {opt};\nCOMMENT ON SEQUENCE {sn} IS '{q(cm)}';\n\n"
        for t in tables:
            up += f"-- {t.name}\n" + render_table(t) + "\n"
            up += "\n".join(render_indexes(t)) + ("\n" if t.idx else "")
            up += "\n".join(render_comments(t)) + "\n\n"
        down = header(ver, name, "down") + "SET search_path = afisha, public;\n\n"
        for t in reversed(tables):
            down += f"DROP TABLE IF EXISTS {t.name} CASCADE;\n"
        if ver == "V003":
            down += "DROP SEQUENCE IF EXISTS order_number_seq;\n"
        if ver == "V001":
            for en, _, _ in reversed(spec.ENUMS):
                down += f"DROP TYPE IF EXISTS {en};\n"
        migrations.append((ver, name, up, down))

    # ---- V007..V019 (ручные файлы src/)
    for ver, name, upf, downf in [
        ("V007", "functions_triggers", "V007_functions_triggers.up.sql", "V007_functions_triggers.down.sql"),
        ("V008", "views", "V008_views.up.sql", "V008_views.down.sql"),
        ("V009", "grants", "V009_grants.up.sql", "V009_grants.down.sql"),
        ("V010", "reference_data", "V010_reference_data.up.sql", "V010_reference_data.down.sql"),
        ("V011", "other_category", "V011_other_category.up.sql", "V011_other_category.down.sql"),
        ("V012", "last_publication", "V012_last_publication.up.sql", "V012_last_publication.down.sql"),
        ("V013", "audit_coverage", "V013_audit_coverage.up.sql", "V013_audit_coverage.down.sql"),
        ("V014", "maintenance_lock", "V014_maintenance_lock.up.sql", "V014_maintenance_lock.down.sql"),
        ("V015", "two_factor_replay", "V015_two_factor_replay.up.sql", "V015_two_factor_replay.down.sql"),
        ("V016", "payment_idempotency", "V016_payment_idempotency.up.sql", "V016_payment_idempotency.down.sql"),
        ("V017", "order_creation_idempotency", "V017_order_creation_idempotency.up.sql", "V017_order_creation_idempotency.down.sql"),
        ("V018", "event_text_contract", "V018_event_text_contract.pg_attver.up.sql", "V018_event_text_contract.down.sql"),
        ("V019", "event_source_freshness", "V019_event_source_freshness.up.sql", "V019_event_source_freshness.down.sql"),
    ]:
        up = read_src(upf)
        down = read_src(downf)
        if ver == "V009":
            up = up.replace("-- {{COLUMN_GRANTS}}", column_grants())
        out_up = header(ver, name, "up") + "SET search_path = afisha, public;\n\n" + up
        out_down = header(ver, name, "down") + "SET search_path = afisha, public;\n\n" + down
        if ver == "V018":
            # These are release hashes, not hashes accepted from the current files.
            if hashlib.sha256(out_up.encode()).hexdigest() != v018_policy.FIXED_UP:
                raise ValueError("V018: неутверждённый up")
            if hashlib.sha256(out_down.encode()).hexdigest() != v018_policy.ORIGINAL_DOWN:
                raise ValueError("V018: неутверждённый down")
            for name_, digest in (("V018.original.up.sql", v018_policy.ORIGINAL_UP),
                                  ("V018.original.down.sql", v018_policy.ORIGINAL_DOWN),
                                  ("V018.compat_helper.sql", v018_policy.COMPAT_HELPER)):
                v018_policy.checked(os.path.join(HERE, "approved_v018", name_), digest)
        migrations.append((ver, name, out_up, out_down))

    # ---- запись
    for f in os.listdir(MIG) if os.path.isdir(MIG) else []:
        os.remove(os.path.join(MIG, f))
    full = ("-- ====================================================================================\n"
            "-- Афиша 11 · полный скрипт схемы БД (PostgreSQL 15+): V000 … V019\n"
            "-- Выполнять от имени владельца (afisha_owner) в базе afisha11 после 00_init_database.sql.\n"
            "-- Скрипт создан автоматически из миграций; редактировать миграции, а не этот файл.\n"
            "-- ====================================================================================\n\n")
    for ver, name, up, down in migrations:
        write(os.path.join(MIG, f"{ver}__{name}.up.sql"), up)
        write(os.path.join(MIG, f"{ver}__{name}.down.sql"), down)
        full += f"-- >>>>>>>>>> {ver} {name}\n{up}\n"
        if ver != "V000":
            full += f"INSERT INTO schema_migration (version, name, checksum) VALUES ('{ver}', '{name}', '{hashlib.sha256(up.encode('utf-8')).hexdigest()}') ON CONFLICT DO NOTHING;\n\n"
        else:
            full += (f"INSERT INTO schema_migration (version, name, checksum) VALUES ('V000', 'init_schema', '{hashlib.sha256(up.encode('utf-8')).hexdigest()}') ON CONFLICT DO NOTHING;\n\n")
    write(os.path.join(OUT, "afisha11_schema_full.sql"), full)
    write(os.path.join(OUT, "data_dictionary.json"), json.dumps(dictionary(), ensure_ascii=False, indent=1))
    n_tables = len(spec.all_tables())
    n_cols = sum(len(t.cols) for t in spec.all_tables())
    n_idx = sum(len(t.idx) for t in spec.all_tables())
    n_chk = sum(1 for t in spec.all_tables() for n, _ in t.cons if n.startswith("chk_"))
    n_fk = sum(1 for t in spec.all_tables() for n, _ in t.cons if n.startswith("fk_"))
    print(f"OK: таблиц {n_tables}, полей {n_cols}, индексов {n_idx}, CHECK {n_chk}, FK {n_fk}")


def column_grants():
    """Для роли-аналитика: SELECT по столбцам без секретов (хэши паролей, ключи)."""
    out = []
    for t in spec.all_tables():
        if any(c.secret for c in t.cols):
            cols = ", ".join(c.name for c in t.cols if not c.secret)
            out.append(f"REVOKE SELECT ON {t.name} FROM afisha_readonly;")
            out.append(f"GRANT SELECT ({cols}) ON {t.name} TO afisha_readonly;")
    return "\n".join(out)


if __name__ == "__main__":
    build()
