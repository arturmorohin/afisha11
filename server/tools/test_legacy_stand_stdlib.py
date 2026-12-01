"""Адресные проверки маршрутизации версий и cleanup стенда; mock, без PostgreSQL."""
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent


def executable(path, text):
    path.write_text(text, encoding='utf8')
    path.chmod(0o700)


class LegacyVersionTest(unittest.TestCase):
    def dispatch(self, version):
        with tempfile.TemporaryDirectory(prefix='legacy-version-') as d:
            root = Path(d)
            (root / 'bin').mkdir()
            (root / 'check/logs').mkdir(parents=True)
            executable(root/'bin/postgres', '#!/bin/bash\nprintf "%s\\n" "$MOCK_VERSION"\n')
            source = (HERE/'swagger_stand.sh').read_text(encoding='utf8')
            start = source.index('  pg_version=$("$B/postgres" --version)')
            end = source.index('  if [[ -x /usr/lib/postgresql/16/bin/postgres ]]', start)
            fragment = source[start:end]
            setup = '''set -eu
source "$HELPER"
B="$MOCK_ROOT/bin"; WORK="$MOCK_ROOT"; V=x; REPO=x; PGUSER=x
run() { echo "RUN:$1"; }
mark() { echo "MARK:$1:$2:$3"; }
'''
            env = dict(os.environ, MOCK_ROOT=str(root), MOCK_VERSION=version, HELPER=str(HERE/'pg_version.sh'))
            return subprocess.run(['bash', '-c', setup + fragment], env=env, text=True, capture_output=True, check=True).stdout.strip()

    def test_debian_suffix_runs_legacy(self):
        self.assertEqual(self.dispatch('postgres (PostgreSQL) 17.11 (Debian 17.11-0+deb13u1)'), 'RUN:legacy_v018')

    def test_supported_exact_1513_and_1711(self):
        for v in ('15.13', '17.11'):
            with self.subTest(v=v): self.assertEqual(self.dispatch(f'postgres (PostgreSQL) {v}'), 'RUN:legacy_v018')
        self.assertEqual(self.dispatch('postgres (PostgreSQL) 15.13 (Debian build)'), 'RUN:legacy_v018')

    def test_other_versions_and_near_matches_are_not_run(self):
        for v in ('17.10', '17.12', '17.110', '17.11.1', '15.130', '16.11'):
            with self.subTest(v=v):
                self.assertEqual(self.dispatch(f'postgres (PostgreSQL) {v} (Debian 17.11-0+deb13u1)'), 'MARK:legacy_v018:NOT_RUN:-')
        self.assertEqual(self.dispatch('other (PostgreSQL) 17.11'), 'MARK:legacy_v018:NOT_RUN:-')

    def test_browser_precondition_checks_exact_minor_not_suffix_substring(self):
        env = dict(os.environ, HELPER=str(HERE/'pg_version.sh'))
        for text, expected in [('postgres (PostgreSQL) 17.11 (Debian 17.11-0+deb13u1)', 0),
                               ('postgres (PostgreSQL) 17.110', 1),
                               ('postgres (PostgreSQL) 17.10 (Debian 17.11)', 1)]:
            p = subprocess.run(['bash', '-c', 'source "$HELPER"; pg_legacy_version_is "$1" 17.11', '_', text], env=env)
            self.assertEqual(p.returncode, expected, text)


class LegacyControlTest(unittest.TestCase):
    def exercise(self, *, test_fails=False, partial_start=False, stop_fails=False, interrupt=False, missing_marker=False):
        with tempfile.TemporaryDirectory(prefix='legacy-control-') as d:
            root = Path(d)
            work, repo, venv, bins = (root / x for x in ('work', 'repo', 'venv', 'bin'))
            for part in (work/'check/status', work/'check/logs', work/'check/tmp', work/'check/socket',
                         repo/'db/tests', venv/'bin', bins): part.mkdir(parents=True)
            source = (HERE/'legacy_v018_stand.sh').read_text(encoding='utf8')
            start = source.index('  run isolation "$V/bin/python" -c ')
            end = source.index('  run initdb ', start)
            source = source[:start] + '  run isolation /bin/true\n' + source[end:]
            script = root/'legacy_v018_stand.sh'
            script.write_text(source, encoding='utf8')
            (root/'pg_version.sh').write_text((HERE/'pg_version.sh').read_text(encoding='utf8'), encoding='utf8')
            executable(bins/'initdb', '''#!/bin/bash
while (($#)); do if [[ $1 == -D ]]; then mkdir -p "$2"; break; fi; shift; done
''')
            executable(bins/'pg_ctl', '''#!/bin/bash
data= action=
while (($#)); do case "$1" in -D) data=$2; shift 2;; start|stop|status) action=$1; shift;; *) shift;; esac; done
case "$action" in
start) : >"$data/postmaster.pid"; [[ ${FAIL_START:-0} != 1 ]] || exit 5;;
status) [[ -f "$data/postmaster.pid" ]];;
stop) [[ ${FAIL_STOP:-0} != 1 ]] || exit 8; rm "$data/postmaster.pid"; : >"$data/stopped";;
*) exit 9;; esac
''')
            executable(bins/'psql', '''#!/bin/bash
case "$*" in
 *'SHOW data_directory'*) echo "$MOCK_WORK/check/data";;
 *'SHOW listen_addresses'*) :;;
 *'SHOW server_version_num'*) echo 170011;;
 *) cat >/dev/null;; esac
''')
            executable(venv/'bin/python', '''#!/bin/bash
[[ ${FAIL_TEST:-0} != 1 ]] || exit 7
if [[ ${HANG_TEST:-0} == 1 ]]; then : >"$MOCK_WORK/check/waiting"; sleep 60; fi
printf '%s\\n' ORIGINAL_VERIFY_NOOP_HISTORY_UNCHANGED=PASS ORIGINAL_TAMPERED_HELPER_REJECTED=PASS ORIGINAL_DOWN_INCOMPATIBLE_ROLLBACK=PASS ORIGINAL_DOWN_FIXED_UP_DATA_METADATA_FTS=PASS
[[ ${MISSING_MARKER:-0} == 1 ]] || echo DATABASE_CLEANUP=PASS
''')
            env = dict(os.environ, MOCK_WORK=str(work), FAIL_TEST=str(int(test_fails)), HANG_TEST=str(int(interrupt)),
                       FAIL_START=str(int(partial_start)), FAIL_STOP=str(int(stop_fails)), MISSING_MARKER=str(int(missing_marker)))
            cmd = ['bash', str(script), '--inside', str(work), str(repo), str(bins), str(venv)]
            if interrupt:
                p = subprocess.Popen(cmd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
                try:
                    deadline = time.monotonic() + 10
                    while not (work/'check/waiting').exists() and p.poll() is None and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertTrue((work/'check/waiting').exists(), 'legacy phase not reached')
                    os.killpg(p.pid, signal.SIGTERM)
                    p.communicate(timeout=10)
                finally:
                    if p.poll() is None:
                        os.killpg(p.pid, signal.SIGKILL)
                        p.communicate()
            else:
                p = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=20)
            statuses = {x.name: x.read_text().strip() for x in (work/'check/status').iterdir()}
            return p.returncode, statuses, (work/'check/data/stopped').exists()

    def test_success_stops_owned_cluster(self):
        rc, statuses, stopped = self.exercise()
        self.assertEqual(rc, 0); self.assertTrue(stopped)
        for name in ('network', 'isolation', 'initdb', 'start', 'identity', 'roles', 'legacy_v018', 'stop'):
            self.assertEqual(statuses[name], 'PASS 0')

    def test_test_failure_still_stops(self):
        rc, statuses, stopped = self.exercise(test_fails=True)
        self.assertNotEqual(rc, 0); self.assertTrue(stopped)
        self.assertEqual(statuses['legacy_v018'], 'FAIL 7'); self.assertEqual(statuses['stop'], 'PASS 0')

    def test_partial_start_still_stops(self):
        rc, statuses, stopped = self.exercise(partial_start=True)
        self.assertNotEqual(rc, 0); self.assertTrue(stopped)
        self.assertEqual(statuses['start'], 'FAIL 5'); self.assertEqual(statuses['stop'], 'PASS 0')

    def test_missing_success_marker_is_failure_and_stops(self):
        rc, statuses, stopped = self.exercise(missing_marker=True)
        self.assertNotEqual(rc, 0); self.assertTrue(stopped)
        self.assertEqual(statuses['legacy_v018'], 'FAIL 1'); self.assertEqual(statuses['stop'], 'PASS 0')

    def test_signal_still_stops_owned_cluster(self):
        rc, statuses, stopped = self.exercise(interrupt=True)
        self.assertNotEqual(rc, 0); self.assertTrue(stopped)
        self.assertEqual(statuses['stop'], 'PASS 0')

    def test_stop_failure_not_reported_as_success(self):
        rc, statuses, stopped = self.exercise(stop_fails=True)
        self.assertNotEqual(rc, 0); self.assertFalse(stopped)
        self.assertEqual(statuses['stop'], 'FAIL 8')


if __name__ == '__main__':
    unittest.main()
