"""Проверка результатов без преобразования разрешённого skip в PASS теста."""
import json
import sys
from pathlib import Path
from xml.etree import ElementTree

ALLOWED_WINDOWS_SKIPS = {
    'client/tests/test_config.py::test_insecure_permissions_do_not_restore':
        'права ACL Windows проверяются отдельно',
}
WINDOWS_SYMLINK_SKIP = ('client/tests/test_config.py::test_config_rejects_symlink',
                        'Windows: символьная ссылка недоступна без дополнительных прав')
JUNCTION_TEST = 'client/tests/test_config.py::test_windows_config_rejects_junction'


def summarize(counts, xml_path, windows):
    keys = ('collected', 'passed', 'failed', 'errors', 'skipped', 'warnings', 'exit_code')
    if any(type(counts.get(k)) is not int or counts[k] < 0 for k in keys):
        raise ValueError('invalid pytest counts')
    root = ElementTree.parse(xml_path).getroot()
    cases = list(root.iter('testcase'))
    def node_id(case):
        return case.get('classname', '').replace('.', '/') + '.py::' + case.get('name', '')
    # Фактический успешный Windows junction обязателен; missing/skip/failure не годится.
    junction_passed = any(node_id(case) == JUNCTION_TEST and not any(
        case.find(name) is not None for name in ('skipped', 'failure', 'error')) for case in cases)
    failures = []
    for case in cases:
        for kind in ('failure', 'error'):
            if case.find(kind) is not None:
                # Имена тестов и категория, без потенциально чувствительного traceback.
                failures.append({'id': node_id(case), 'kind': kind})
    skips = []
    for case in cases:
        skipped = case.find('skipped')
        if skipped is None:
            continue
        ident = node_id(case)
        reason = skipped.get('message', '')
        allowed = windows and (ALLOWED_WINDOWS_SKIPS.get(ident) == reason or
                               ((ident, reason) == WINDOWS_SYMLINK_SKIP and junction_passed))
        skips.append({'id': ident, 'reason': reason, 'allowed': allowed})
    if len(skips) != counts['skipped']:
        raise ValueError('JUnit and pytest skip counts differ')
    unexpected = [item for item in skips if not item['allowed']]
    acceptable = (counts['collected'] > 0 and counts['passed'] > 0 and counts['exit_code'] == 0 and not counts['failed']
                  and not counts['errors'] and counts['passed'] + counts['skipped'] == counts['collected']
                  and not unexpected)
    return {**counts, 'failures': failures, 'skips': skips, 'unexpected_skips': unexpected, 'acceptable': acceptable}


def main():
    if len(sys.argv) != 5:
        raise SystemExit('usage: junit_report COUNTS JUNIT OUTPUT windows|other')
    counts_path, xml_path, out, platform = sys.argv[1:]
    counts = json.loads(Path(counts_path).read_text(encoding='utf8'))
    result = summarize(counts, xml_path, platform == 'windows')
    Path(out).write_text(json.dumps(result, ensure_ascii=False), encoding='utf8')
    print('TEST_RESULTS=ACCEPTABLE' if result['acceptable'] else 'TEST_RESULTS=INCOMPLETE')
    return 0 if result['acceptable'] else 1


if __name__ == '__main__':
    sys.exit(main())
