import importlib.metadata
import json
from pathlib import Path
import pytest
from client.tools.junit_report import summarize
from client.tools.venv_guard import compare


def counts(**kw):
    return {'collected': kw.get('collected', 2), 'passed': kw.get('passed', 1),
            'failed': kw.get('failed', 0), 'errors': kw.get('errors', 0),
            'skipped': kw.get('skipped', 1), 'warnings': kw.get('warnings', 0),
            'exit_code': kw.get('exit_code', 0)}


def xml(tmp_path, classname='client.tests.test_config', name='test_insecure_permissions_do_not_restore',
        reason='права ACL Windows проверяются отдельно'):
    import xml.etree.ElementTree as ET
    root = ET.Element('testsuites'); suite = ET.SubElement(root, 'testsuite')
    case = ET.SubElement(suite, 'testcase', classname=classname, name=name)
    ET.SubElement(case, 'skipped', message=reason)
    p = tmp_path / 'j.xml'; ET.ElementTree(root).write(p, encoding='utf-8'); return p


def test_only_specific_skip_on_windows(tmp_path):
    result = summarize(counts(), xml(tmp_path), True)
    assert result['acceptable'] and result['skipped'] == 1 and result['passed'] == 1
    assert result['skips'][0]['allowed'] and not result['unexpected_skips']
    assert not summarize(counts(collected=1, passed=0), xml(tmp_path), True)['acceptable']
    assert not summarize(counts(), xml(tmp_path), False)['acceptable']
    assert not summarize(counts(), xml(tmp_path, name='other'), True)['acceptable']
    assert not summarize(counts(), xml(tmp_path, reason='не та причина'), True)['acceptable']


def test_results_preserved_on_failure_or_collection_error(tmp_path):
    data = counts(collected=2, passed=0, failed=1, skipped=1, exit_code=1, warnings=3)
    result = summarize(data, xml(tmp_path), True)
    assert not result['acceptable'] and result['failed'] == 1 and result['warnings'] == 3
    data = counts(collected=0, passed=0, errors=1, skipped=1, exit_code=2)
    assert not summarize(data, xml(tmp_path), True)['acceptable']


def test_missing_counts_and_xml_disagreement_rejected(tmp_path):
    with pytest.raises(ValueError): summarize(counts(skipped=0), xml(tmp_path), True)
    with pytest.raises(ValueError): summarize({'passed': 1}, xml(tmp_path), True)


def test_venv_guard_allows_detecting_only_exact_differences(tmp_path):
    req = tmp_path / 'requirements.txt'; req.write_text('PySide6==6.8.3\ntzdata==2025.2\n')
    def installed(name):
        if name == 'tzdata': raise importlib.metadata.PackageNotFoundError(name)
        return '6.8.3'
    assert compare(req, installed) == [{'name':'tzdata','expected':'2025.2','installed':None}]
    assert len(compare(req, lambda name: '0.0')) == 2
    req.write_text('requests>=2\n')
    with pytest.raises(ValueError): compare(req, installed)


def test_symlink_preflight_cleans_only_its_probe_files(tmp_path, monkeypatch):
    from client.tools.symlink_probe import main
    unrelated = tmp_path / 'user-file'; unrelated.write_text('untouched')
    def denied(self, target):
        raise OSError('not permitted')
    monkeypatch.setattr(Path, 'symlink_to', denied)
    assert main(tmp_path) == 3
    assert unrelated.read_text() == 'untouched'
    assert not (tmp_path / 'link-target').exists()


def test_symlink_preflight_never_replaces_existing_file(tmp_path):
    from client.tools.symlink_probe import main
    target = tmp_path / 'link-target'; target.write_text('existing')
    assert main(tmp_path) == 1 and target.read_text() == 'existing'


def test_windows_symlink_skip_requires_actual_passing_junction(tmp_path):
    import xml.etree.ElementTree as ET
    from client.tools.junit_report import WINDOWS_SYMLINK_SKIP, JUNCTION_TEST
    path = tmp_path / 'j.xml'; root = ET.Element('testsuites'); suite = ET.SubElement(root, 'testsuite')
    sym = ET.SubElement(suite, 'testcase', classname='client.tests.test_config', name='test_config_rejects_symlink')
    ET.SubElement(sym, 'skipped', message=WINDOWS_SYMLINK_SKIP[1])
    junction = ET.SubElement(suite, 'testcase', classname='client.tests.test_config', name='test_windows_config_rejects_junction')
    ET.ElementTree(root).write(path, encoding='utf-8')
    assert summarize(counts(), path, True)['acceptable']
    assert not summarize(counts(), path, False)['acceptable']
    ET.SubElement(junction, 'skipped', message='нет junction')
    ET.ElementTree(root).write(path, encoding='utf-8')
    c = counts(collected=2, passed=0, skipped=2)
    assert not summarize(c, path, True)['acceptable']
    suite.remove(junction); ET.ElementTree(root).write(path, encoding='utf-8')
    assert not summarize(counts(), path, True)['acceptable']


def test_junction_failure_does_not_authorize_symlink_skip(tmp_path):
    import xml.etree.ElementTree as ET
    from client.tools.junit_report import WINDOWS_SYMLINK_SKIP
    root = ET.Element('testsuites'); suite = ET.SubElement(root, 'testsuite')
    sym = ET.SubElement(suite, 'testcase', classname='client.tests.test_config', name='test_config_rejects_symlink')
    ET.SubElement(sym, 'skipped', message=WINDOWS_SYMLINK_SKIP[1])
    junction = ET.SubElement(suite, 'testcase', classname='client.tests.test_config', name='test_windows_config_rejects_junction')
    ET.SubElement(junction, 'failure', message='failed')
    path = tmp_path / 'j.xml'; ET.ElementTree(root).write(path, encoding='utf-8')
    result = summarize(counts(collected=2, passed=0, failed=1, skipped=1, exit_code=1), path, True)
    assert not result['acceptable'] and not result['skips'][0]['allowed']


def test_component_with_no_symlink_skip_does_not_require_junction(tmp_path):
    import xml.etree.ElementTree as ET
    root = ET.Element('testsuites'); suite = ET.SubElement(root, 'testsuite')
    ET.SubElement(suite, 'testcase', classname='client.tests.test_window', name='test_window')
    path = tmp_path / 'j.xml'; ET.ElementTree(root).write(path, encoding='utf-8')
    assert summarize(counts(collected=1, passed=1, skipped=0), path, True)['acceptable']


def test_acceptance_entrypoints_do_not_audit_or_change_existing_environment():
    tools = Path(__file__).resolve().parents[1] / 'tools'
    local = (tools / 'acceptance_local_windows.ps1').read_text(encoding='utf-8-sig')
    gui = (tools / 'acceptance_windows.ps1').read_text(encoding='utf-8-sig')
    common = (tools / 'acceptance_common.ps1').read_text(encoding='utf-8-sig')
    for script in (local, gui, common):
        assert 'Assert-SafeAncestorChain' not in script
        assert 'Assert-VenvIntegrityPermissions' not in script
        assert 'Set-Acl' not in script
    assert "Test-Venv $VenvPython $false" in local
    assert "Test-Venv $VenvPython $false" in gui
    assert "'client/tests/test_media.py'" in local
    assert "$local.local_tests_completed -cne 'PASS'" in gui
    assert "--no-save-settings" in gui and 'ACL_CONFIG_CREATE_FAILED' not in gui
    assert "settings_persistence='BLOCKED_OR_NOT_RUN'" in gui
    assert "$report.overall='INCOMPLETE'" in gui
    assert "$report.config_ancestor_refusal = Run-Test" in local
    assert "vault-clean" in gui and "geometry-clean" in gui
    assert "STOP_AND_CLEANUP=PASS" in gui


def test_waituntil_lambdas_return_boolean_expressions():
    """pytest-qt требует None/True/False, а не контейнер или виджет."""
    import ast
    source = (Path(__file__).parent / 'test_window.py').read_text(encoding='utf8')
    tree = ast.parse(source)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == 'waitUntil']
    assert calls
    for call in calls:
        cb = call.args[0]
        if not isinstance(cb, ast.Lambda):
            assert isinstance(cb, ast.Attribute) and cb.attr == 'is_set', cb.lineno
            continue
        expr = cb.body
        is_boolean = (isinstance(expr, ast.Compare)
                      or (isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not))
                      or (isinstance(expr, ast.Call) and
                          ((isinstance(expr.func, ast.Name) and expr.func.id in ('bool', 'any'))
                           or (isinstance(expr.func, ast.Attribute) and expr.func.attr == 'isEnabled'))))
        assert is_boolean, f'waitUntil callback line {call.lineno}'
    test = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'test_gui_responsive_and_close_during_read')
    body = ast.get_source_segment(source, test)
    for required in ('started.is_set', 'QTimer.singleShot', 'bool(heartbeat)', 'win.close()',
                     'not win.isVisible()', 'not finished.is_set()', 'release.set()', 'finished.is_set', 'not win.tasks'):
        assert required in body


def test_resumption_preserves_original_evidence_and_reports_groups():
    tools = Path(__file__).resolve().parents[1] / 'tools'
    resume = (tools / 'acceptance_resume_qt_windows.ps1').read_text(encoding='utf-8-sig')
    local = (tools / 'acceptance_local_windows.ps1').read_text(encoding='utf-8-sig')
    common = (tools / 'acceptance_common.ps1').read_text(encoding='utf-8-sig')
    gui = (tools / 'acceptance_windows.ps1').read_text(encoding='utf-8-sig')
    assert 'previous_report_sha256=$oldHash' in resume and 'evidence_heads=' in resume
    assert "component_qt=$ExpectedHead" in resume and 'config_positive=$oldHead' in resume
    assert "$report.component_qt = Run-Test 'component'" in resume
    assert 'Get-AcceptanceNonPassGroups $report' in local and 'NON_PASS_GROUPS' in local
    assert "$local.component_qt.status -cne 'PASS'" in gui
    assert "$local.config_positive.status -cne 'PASS'" not in gui
    assert 'PYTHONUTF8' in common and 'PYTHONIOENCODING' in common and '[Console]::OutputEncoding' in common
    assert 'Set-AcceptanceUtf8' in local and 'Set-AcceptanceUtf8' in resume and 'Set-AcceptanceUtf8' in gui
