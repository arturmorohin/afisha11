"""Фактические счётчики pytest, включая ошибки сбора и setup/teardown."""
import json
import os
from pathlib import Path


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get('AFISHA_TEST_COUNTS_PATH')
    if not path:
        return
    reporter = session.config.pluginmanager.get_plugin('terminalreporter')
    stats = reporter.stats if reporter else {}
    data = {'collected': session.testscollected, 'passed': len(stats.get('passed', [])),
            'failed': len(stats.get('failed', [])), 'errors': len(stats.get('error', [])),
            'skipped': len(stats.get('skipped', [])), 'warnings': len(stats.get('warnings', [])),
            'exit_code': int(exitstatus)}
    Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding='utf8')
