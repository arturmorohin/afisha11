"""Регрессия синтетической диагностики: тот же предикат, а не текстовое приближение."""
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'server/tools/v018_pg17_diagnostic_instrument.py'
spec = importlib.util.spec_from_file_location('v018_diagnostic', SCRIPT)
diag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diag)


def test_instrumentation_preserves_guard_and_uses_native_comparisons(tmp_path):
    source = (ROOT / 'db/out/afisha11_schema_full.sql').read_text(encoding='utf8')
    marker = 'col.attstattarget IS NOT DISTINCT FROM vec_stats'
    assert source.count(marker) == 1
    for old in (False, True):
        text = source.replace(marker, 'col.attstattarget=vec_stats') if old else source
        src, out = tmp_path / 'schema.sql', tmp_path / 'instrumented.sql'
        src.write_text(text, encoding='utf8')
        subprocess.run([sys.executable, str(SCRIPT), str(src), str(out)], check=True)
        instrumented = out.read_text(encoding='utf8')
        assert instrumented.replace(diag.block(old_stats_equality=old), '', 1) == text
        stats = next(line for line in instrumented.splitlines() if "'statistics' AS field" in line)
        assert ('((col.attstattarget) = (vec_stats))' if old else
                '((col.attstattarget) IS NOT DISTINCT FROM (vec_stats))') in stats
        acl = next(line for line in instrumented.splitlines() if "'view' AS kind" in line and "'acl' AS field" in line)
        assert '((c.relacl) IS NOT DISTINCT FROM (old.relacl))' in acl
        default = next(line for line in instrumented.splitlines() if "'default_md5' AS field" in line)
        assert 'IS NOT DISTINCT FROM (old.def)' in default  # сравнение до хэширования
    src.write_text(source.replace(marker, 'col.attstattarget <> vec_stats'), encoding='utf8')
    assert subprocess.run([sys.executable, str(SCRIPT), str(src), str(out)], capture_output=True).returncode != 0


def test_report_ignores_sql_context_and_matches_only_actual_notice(tmp_path):
    log = tmp_path / 'schema.log'
    log.write_text("CONTEXT: RAISE NOTICE 'V018_DIAG|kind=%'\n"
                   "NOTICE:  V018_DIAG|kind=column|object=event.search_vector|property=statistics|expected=<null>|actual=<null>|matched=UNKNOWN\n"
                   "psql:/tmp/schema.sql:23: NOTICE:  V018_DIAG|kind=view|object=v|property=acl|expected=x|actual=y|matched=false\n",
                   encoding='utf8')
    out = subprocess.check_output([sys.executable, str(SCRIPT), '--report', str(log)], text=True)
    assert out.count('V018_DIAG|') == 2
    assert out.startswith('DIAG_DIFFERENCES=2\n')
    assert 'matched=UNKNOWN' in out and 'CONTEXT' not in out
