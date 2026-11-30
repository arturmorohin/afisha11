#!/usr/bin/env python3
"""Инструментирование расходной чистой V018: исходный отказ не подавляется.

Диагностика содержит лишь названия объектов, ACL тестовых ролей, простые свойства и
хэши определений/комментариев. Пользовательские строки не считываются и не печатаются.
"""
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


def part(kind, name, field, expected, actual, source, extra=''):
    return f"SELECT '{kind}' AS kind, {name} AS name, '{field}' AS field, ({expected})::text AS expected, ({actual})::text AS actual {source} {extra}"


def block():
    rows = []
    for field, exp, got in (
        ('owner', 'pg_get_userbyid(old.relowner)', 'pg_get_userbyid(c.relowner)'),
        ('acl', 'old.relacl', 'c.relacl'), ('options', 'old.reloptions', 'c.reloptions'),
        ('comment_md5', 'md5(old.comment)', "md5(obj_description(c.oid,'pg_class'))"),
    ):
        rows.append(part('view', 'old.relname', field, exp, got, VIEW))
    for field, exp, got in (
        ('acl', 'old.attacl', 'col.attacl'),
        ('comment_md5', 'md5(old.comment)', 'md5(col_description(col.attrelid,col.attnum))'),
        ('default_md5', 'md5(old.def)', 'md5(pg_get_expr(ad.adbin,ad.adrelid))'),
        ('exists', 'true', 'col.attnum IS NOT NULL'),
    ):
        rows.append(part('view_column', "v.relname||'.'||old.attname", field, exp, got, COLUMN))
    for field, exp, got in (
        ('enabled', 'old.tgenabled', 't.tgenabled'),
        ('definition_md5', 'md5(old.definition)', 'md5(pg_get_triggerdef(t.oid,false))'),
        ('comment_md5', 'md5(old.comment)', "md5(obj_description(t.oid,'pg_trigger'))"),
    ):
        rows.append(part('trigger', 'old.tgname', field, exp, got, TRIGGER))
    for field, exp, got in (
        ('acl', 'vec_acl', 'col.attacl'), ('statistics', 'vec_stats', 'col.attstattarget'),
        ('storage', 'vec_storage', 'col.attstorage'), ('compression', 'vec_compression', 'col.attcompression'),
        ('options', 'vec_options', 'col.attoptions'), ('not_null', 'vec_notnull', 'col.attnotnull'),
        ('comment_md5', 'md5(vec_comment)', 'md5(col_description(col.attrelid,col.attnum))'),
    ):
        rows.append(part('column', "'event.search_vector'", field, exp, got, VECTOR))
    for field, exp, got in (
        ('definition_md5', 'md5(idx_def)', "md5(pg_get_indexdef('afisha.ft_event_search_vector'::regclass))"),
        ('comment_md5', 'md5(idx_comment)', "md5(obj_description('afisha.ft_event_search_vector'::regclass,'pg_class'))"),
    ):
        rows.append(part('index', "'ft_event_search_vector'", field, exp, got, ''))
    selects = '\nUNION ALL\n'.join(rows)
    return f'''    -- Только тестовые метаданные; стандартный IF/RAISE ниже не изменён.
    FOR r IN SELECT kind,name,field,expected,actual FROM (
{selects}
    ) diagnostic WHERE expected IS DISTINCT FROM actual ORDER BY kind,name,field LOOP
        RAISE NOTICE 'V018_DIAG|kind=%|object=%|property=%|expected=%|actual=%',
            r.kind, r.name, r.field, COALESCE(r.expected,'<null>'), COALESCE(r.actual,'<null>');
    END LOOP;
'''


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--report':
        lines = Path(sys.argv[2]).read_text(encoding='utf8', errors='replace').splitlines()
        found = [line[line.index('V018_DIAG|'):] for line in lines if 'V018_DIAG|' in line]
        print('DIAG_DIFFERENCES=' + str(len(found)))
        for line in found:
            print(line)
        return
    if len(sys.argv) != 3:
        raise SystemExit('usage: instrument INPUT OUTPUT | --report LOG')
    data = Path(sys.argv[1]).read_text(encoding='utf8')
    if data.count(MARKER) != 1:
        raise SystemExit('V018 diagnostic marker missing or ambiguous')
    Path(sys.argv[2]).write_text(data.replace(MARKER, block() + MARKER, 1), encoding='utf8')


if __name__ == '__main__':
    main()
