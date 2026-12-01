#!/usr/bin/env python3
"""Инструментирование синтетической чистой схемы: исходный IF/RAISE не меняется.

Сравнения выполняются в исходных типах, печатаются только синтетические метаданные;
тексты определений и комментариев заменены хэшами. `UNKNOWN` виден отдельно от FALSE.
"""
import re
import sys
from pathlib import Path

MARKER = '    -- Отказ вместо приблизительного восстановления, даже если PostgreSQL принял DDL.\n'
VIEW = "FROM v018_views old JOIN pg_class c ON c.oid=format('afisha.%I',old.relname)::regclass"
COLUMN = """FROM v018_view_cols old JOIN v018_views v ON v.oid=old.attrelid
 LEFT JOIN pg_attribute col ON col.attrelid=format('afisha.%I',v.relname)::regclass
   AND col.attname=old.attname AND NOT col.attisdropped
 LEFT JOIN pg_attrdef ad ON ad.adrelid=col.attrelid AND ad.adnum=col.attnum"""
TRIGGER = "FROM v018_triggers old JOIN pg_trigger t ON t.tgrelid='afisha.event'::regclass AND t.tgname=old.tgname"
VECTOR = "FROM pg_attribute col WHERE col.attrelid='afisha.event'::regclass AND col.attname='search_vector' AND NOT col.attisdropped"


def part(kind, name, field, expected, actual, source, *, equality=False, hashed=False, expected_display=None, actual_display=None):
    # Предикат вычисляется ДО преобразования в text/хэш — как в защитном IF.
    match = f'(({actual}) = ({expected}))' if equality else f'(({actual}) IS NOT DISTINCT FROM ({expected}))'
    ex = expected_display or (f'md5({expected})' if hashed else expected)
    ac = actual_display or (f'md5({actual})' if hashed else actual)
    return (f"SELECT '{kind}' AS kind, {name} AS name, '{field}' AS field, "
            f"({ex})::text AS expected, ({ac})::text AS actual, {match} AS matched {source}")


def block(old_stats_equality=False):
    rows = [
        part('view', 'old.relname', 'owner', 'old.relowner', 'c.relowner', VIEW,
             expected_display='pg_get_userbyid(old.relowner)', actual_display='pg_get_userbyid(c.relowner)'),
    ]
    for field, exp, got, hashed in (
        ('acl', 'old.relacl', 'c.relacl', False), ('options', 'old.reloptions', 'c.reloptions', False),
        ('comment_md5', 'old.comment', "obj_description(c.oid,'pg_class')", True),
    ):
        rows.append(part('view', 'old.relname', field, exp, got, VIEW, hashed=hashed))
    for field, exp, got, hashed in (
        ('acl', 'old.attacl', 'col.attacl', False),
        ('comment_md5', 'old.comment', 'col_description(col.attrelid,col.attnum)', True),
        ('default_md5', 'old.def', 'pg_get_expr(ad.adbin,ad.adrelid)', True),
        ('exists', 'true', 'col.attnum IS NOT NULL', False),
    ):
        rows.append(part('view_column', "v.relname||'.'||old.attname", field, exp, got, COLUMN, hashed=hashed))
    for field, exp, got, hashed in (
        ('enabled', 'old.tgenabled', 't.tgenabled', False),
        ('definition_md5', 'old.definition', 'pg_get_triggerdef(t.oid,false)', True),
        ('comment_md5', 'old.comment', "obj_description(t.oid,'pg_trigger')", True),
    ):
        rows.append(part('trigger', 'old.tgname', field, exp, got, TRIGGER, hashed=hashed))
    for field, exp, got, equality, hashed in (
        ('acl', 'vec_acl', 'col.attacl', False, False),
        # Отражает '=' старого HEAD или NULL-safe проверку исправленного HEAD.
        ('statistics', 'vec_stats', 'col.attstattarget', old_stats_equality, False),
        ('storage', 'vec_storage', 'col.attstorage', True, False),
        ('compression', 'vec_compression', 'col.attcompression', True, False),
        ('options', 'vec_options', 'col.attoptions', False, False),
        ('not_null', 'vec_notnull', 'col.attnotnull', True, False),
        ('comment_md5', 'vec_comment', 'col_description(col.attrelid,col.attnum)', False, True),
    ):
        rows.append(part('column', "'event.search_vector'", field, exp, got, VECTOR, equality=equality, hashed=hashed))
    rows.append(part('column', "'event.search_vector'", 'exists', 'true',
        "EXISTS (SELECT 1 FROM pg_attribute col WHERE col.attrelid='afisha.event'::regclass AND col.attname='search_vector' AND NOT col.attisdropped)", ''))
    for field, exp, got in (
        ('definition_md5', 'idx_def', "pg_get_indexdef('afisha.ft_event_search_vector'::regclass)"),
        ('comment_md5', 'idx_comment', "obj_description('afisha.ft_event_search_vector'::regclass,'pg_class')"),
    ):
        rows.append(part('index', "'ft_event_search_vector'", field, exp, got, '', hashed=True))
    selects = '\nUNION ALL\n'.join(rows)
    return f'''    -- Сравнения в исходных типах; стандартный IF/RAISE ниже не изменён.
    FOR r IN SELECT kind,name,field,expected,actual,matched FROM (
{selects}
    ) diagnostic WHERE matched IS NOT TRUE ORDER BY kind,name,field LOOP
        RAISE NOTICE 'V018_DIAG|kind=%|object=%|property=%|expected=%|actual=%|matched=%',
            r.kind, r.name, r.field, COALESCE(r.expected,'<null>'), COALESCE(r.actual,'<null>'), COALESCE(r.matched::text,'UNKNOWN');
    END LOOP;
'''


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--report':
        lines = Path(sys.argv[2]).read_text(encoding='utf8', errors='replace').splitlines()
        pattern = re.compile(r'^(?:psql:[^:]*:\d+:\s*)?NOTICE:\s+(V018_DIAG\|.*)$')
        found = [match.group(1) for line in lines if (match := pattern.match(line))]
        print('DIAG_DIFFERENCES=' + str(len(found)))
        for line in found:
            print(line)
        return
    if len(sys.argv) != 3:
        raise SystemExit('usage: instrument INPUT OUTPUT | --report LOG')
    data = Path(sys.argv[1]).read_text(encoding='utf8')
    if data.count(MARKER) != 1:
        raise SystemExit('V018 diagnostic marker missing or ambiguous')
    # Проверяем, что диагностические предикаты соответствуют проверяемому HEAD.
    for exact in ("col.attstorage=vec_storage", "col.attcompression=vec_compression", "col.attnotnull=vec_notnull"):
        if data.count(exact) != 1:
            raise SystemExit('V018 diagnostic predicate mismatch: ' + exact)
    old = data.count('col.attstattarget=vec_stats')
    new = data.count('col.attstattarget IS NOT DISTINCT FROM vec_stats')
    if (old, new) not in ((1, 0), (0, 1)):
        raise SystemExit('V018 diagnostic statistics predicate mismatch')
    Path(sys.argv[2]).write_text(data.replace(MARKER, block(old_stats_equality=bool(old)) + MARKER, 1), encoding='utf8')


if __name__ == '__main__':
    main()
