"""Изолированные mock-тесты управления VM-пакетом, не тест PostgreSQL/сети.

Запускают точную внутреннюю ветвь shell-сценария с заменой пути к бинарникам и
проверки изоляции на заглушки. Проверяют отдельные статусы и cleanup при успехе,
падении теста и частично успешном старте; реально БД и сетевые namespace не создают.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class VmControlTest(unittest.TestCase):
    def exercise(self, fail_test='', fail_start=False, fail_stop=False):
        with tempfile.TemporaryDirectory(prefix='afisha-vm-control-') as temp:
            root = Path(temp)
            work, repo, venv, bins = (root / name for name in ('work', 'repo', 'venv', 'bin'))
            for part in (work / 'check/status', work / 'check/logs', work / 'check/tmp',
                         work / 'check/socket', repo / 'db/out', repo / 'server', venv / 'bin', bins):
                part.mkdir(parents=True)
            (repo / 'db/out/afisha11_schema_full.sql').write_text('-- synthetic\n')
            source = (HERE / 'pt53_pt54_debian13.sh').read_text(encoding='utf8')
            start = source.index('  run isolation "$VENV/bin/python" -c ')
            end = source.index('  run initdb ', start)
            source = source[:start] + '  run isolation /bin/true\n' + source[end:]
            old = '  B=/usr/lib/postgresql/17/bin\n'
            self.assertEqual(source.count(old), 1)
            source = source.replace(old, '  B=' + str(bins) + '\n')
            script = root / 'script.sh'
            script.write_text(source, encoding='utf8')
            def executable(path, text):
                path.write_text(text, encoding='utf8')
                path.chmod(0o700)
            executable(bins / 'initdb', '''#!/bin/bash
while [[ $# -gt 0 ]]; do if [[ $1 == -D ]]; then mkdir -p "$2"; break; fi; shift; done
''')
            executable(bins / 'pg_ctl', '''#!/bin/bash
data= action=
while [[ $# -gt 0 ]]; do
  case "$1" in -D) data=$2; shift 2;; start|stop|status) action=$1; shift;; *) shift;; esac
done
case "$action" in
 start) : >"$data/postmaster.pid"; [[ ${MOCK_FAIL_START:-0} != 1 ]] || exit 5;;
 status) [[ -f "$data/postmaster.pid" ]];;
 stop) [[ ${MOCK_FAIL_STOP:-0} != 1 ]] || exit 8; rm "$data/postmaster.pid"; : >"$data/stopped";;
 *) exit 9;;
esac
''')
            executable(bins / 'psql', '''#!/bin/bash
all="$*"
case "$all" in
 *'SHOW data_directory'*) printf '%s\\n' "$MOCK_WORK/check/data";;
 *'SHOW listen_addresses'*) :;;
 *'SHOW server_version'*) echo '17.11';;
 *) cat >/dev/null;;
esac
''')
            executable(venv / 'bin/python', '''#!/bin/bash
if [[ ${1:-} == -m && ${2:-} == pytest ]]; then
  if [[ -n ${MOCK_FAIL_TEST:-} && $* == *"$MOCK_FAIL_TEST"* ]]; then echo '1 failed'; exit 7; fi
  echo '1 passed in 0.01s'; exit 0
fi
exec /usr/bin/python3 "$@"
''')
            env = dict(os.environ, MOCK_WORK=str(work), MOCK_FAIL_TEST=fail_test,
                       MOCK_FAIL_START='1' if fail_start else '0', MOCK_FAIL_STOP='1' if fail_stop else '0')
            result = subprocess.run(['/bin/bash', str(script), '--isolated', str(work), str(repo), str(venv)],
                                    env=env, text=True, capture_output=True, timeout=20)
            statuses = {p.name: p.read_text().strip() for p in (work / 'check/status').iterdir()}
            return result.returncode, statuses, (work / 'check/data/stopped').exists()

    def test_success_and_stop(self):
        rc, statuses, stopped = self.exercise()
        self.assertEqual(rc, 0)
        self.assertTrue(stopped)
        for name in ('network', 'isolation', 'initdb', 'start', 'identity', 'roles', 'extensions',
                     'schema', 'snapshot', 'example', 'ua001', 'stop'):
            self.assertEqual(statuses[name], 'PASS 0')

    def test_failure_does_not_suppress_other_tests_or_cleanup(self):
        rc, statuses, stopped = self.exercise(fail_test='test_pt53_execute_order_example_from_spec')
        self.assertNotEqual(rc, 0)
        self.assertEqual(statuses['example'], 'FAIL 7')
        self.assertEqual(statuses['snapshot'], 'PASS 0')
        self.assertEqual(statuses['ua001'], 'PASS 0')
        self.assertEqual(statuses['stop'], 'PASS 0')
        self.assertTrue(stopped)

    def test_partial_start_still_stops_own_cluster(self):
        rc, statuses, stopped = self.exercise(fail_start=True)
        self.assertNotEqual(rc, 0)
        self.assertEqual(statuses['start'], 'FAIL 5')
        self.assertEqual(statuses['stop'], 'PASS 0')
        self.assertNotIn('schema', statuses)
        self.assertTrue(stopped)

    def test_stop_failure_is_not_reported_success(self):
        rc, statuses, stopped = self.exercise(fail_stop=True)
        self.assertNotEqual(rc, 0)
        self.assertEqual(statuses['stop'], 'FAIL 8')
        self.assertFalse(stopped)


if __name__ == '__main__':
    unittest.main()
