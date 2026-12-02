"""Модели DACL; не подменяют испытание настоящих ACL Windows."""
from copy import deepcopy
import pytest
from client.tools.acl_policy import evaluate

USER = 'S-1-5-21-1-2-3-1001'; OTHER = 'S-1-5-21-1-2-3-1002'
ADMINS = 'S-1-5-32-544'; SYSTEM = 'S-1-5-18'; EVERYONE = 'S-1-1-0'


def ace(sid, mask, **kwargs):
    return {'sid': sid, 'mask': mask, 'access': kwargs.get('access', 'allow'),
            'inherited': kwargs.get('inherited', False), 'inherit_only': kwargs.get('inherit_only', False),
            'object_inherit': kwargs.get('object_inherit', False), 'container_inherit': kwargs.get('container_inherit', False)}


def snapshot(owner=USER, aces=None, **kwargs):
    return {'current_sid': USER, 'owner_sid': owner, 'elevated': kwargs.get('elevated', False),
            'is_directory': kwargs.get('is_directory', True), 'dacl_present': kwargs.get('dacl_present', True),
            'aces': aces if aces is not None else [ace(USER, 0x1f01ff), ace(SYSTEM, 0x1f01ff), ace(ADMINS, 0x1f01ff)]}


@pytest.mark.parametrize('owner', [USER, ADMINS, SYSTEM])
def test_trusted_owner_with_safe_dacl(owner):
    result = evaluate(snapshot(owner=owner))
    assert result['acceptable'] and not result['issues']


def test_unknown_owner_or_null_dacl_rejected():
    assert 'UNTRUSTED_OWNER' in evaluate(snapshot(owner=OTHER))['issues']
    assert 'MISSING_OWNER' in evaluate(snapshot(owner=None))['issues']
    assert 'NULL_OR_ABSENT_DACL' in evaluate(snapshot(dacl_present=False))['issues']


def test_read_is_reported_separately_and_write_delete_denied():
    result = evaluate(snapshot(aces=[ace(USER, 0x1f01ff), ace(EVERYONE, 0x20089)]))
    assert result['acceptable'] and result['untrusted_read_aces'] and not result['untrusted_write_delete_aces']
    result = evaluate(snapshot(aces=[ace(EVERYONE, 0x10002, inherited=True)]))
    assert not result['acceptable'] and result['untrusted_write_delete_aces'][0]['inherited']


def test_changing_permissions_and_ownership_is_not_merely_write():
    result = evaluate(snapshot(aces=[ace(OTHER, 0x40000 | 0x80000)]))
    assert 'UNTRUSTED_CHANGE_PERMISSIONS_OR_OWNER' in result['issues']
    assert not result['untrusted_write_delete_aces'] and result['untrusted_change_rights_aces']


def test_inheritance_propagating_ace_not_ignored():
    rule = ace(EVERYONE, 2, inherit_only=True, object_inherit=True, inherited=True)
    assert not evaluate(snapshot(aces=[rule]))['acceptable']
    assert evaluate(snapshot(aces=[rule], is_directory=False))['acceptable']
    creator = ace('S-1-3-0', 0x1f01ff, inherit_only=True, object_inherit=True)
    assert evaluate(snapshot(aces=[creator]))['acceptable']
    assert not evaluate(snapshot(aces=[ace('S-1-3-0', 2)]))['acceptable']


def test_deny_never_justifies_untrusted_allow_and_unknown_ace_fails():
    result = evaluate(snapshot(aces=[ace(EVERYONE, 2, access='deny'), ace(EVERYONE, 2)]))
    assert not result['acceptable']
    assert 'UNSUPPORTED_ACE' in evaluate(snapshot(aces=[ace(EVERYONE, 2, access='unsupported')]))['issues']


def test_snapshot_validation_is_fail_closed():
    s = snapshot(); s['elevated'] = 'false'
    with pytest.raises(ValueError): evaluate(s)
    s = snapshot(); s['aces'][0]['mask'] = -1
    with pytest.raises(ValueError): evaluate(s)


def test_cli_keeps_read_only_diagnostic_on_rejection(tmp_path):
    import json
    import subprocess
    import sys
    data = snapshot(owner=OTHER, aces=[ace(EVERYONE, 0x40000, inherited=True)])
    source = tmp_path / 'input.json'; result = tmp_path / 'output.json'
    source.write_text(json.dumps(data), encoding='utf8')
    run = subprocess.run([sys.executable, '-m', 'client.tools.acl_policy', str(source), str(result)],
                         capture_output=True, text=True, timeout=10)
    assert run.returncode == 1
    actual = json.loads(result.read_text(encoding='utf8'))
    assert actual['owner_sid'] == OTHER and actual['current_sid'] == USER and actual['elevated'] is False
    assert not actual['acceptable'] and 'UNTRUSTED_OWNER' in actual['issues']
    assert actual['untrusted_change_rights_aces'][0]['sid'] == EVERYONE


def test_ancestor_rejects_delete_child_and_control_but_not_create():
    from client.app.windows_acl_policy import evaluate_ancestor
    assert not evaluate_ancestor(snapshot(aces=[ace(EVERYONE, 2)]))
    assert 'UNTRUSTED_DELETE_CHILD_OR_CONTROL' in evaluate_ancestor(snapshot(aces=[ace(EVERYONE, 0x40)]))
    assert 'UNTRUSTED_DELETE_CHILD_OR_CONTROL' in evaluate_ancestor(snapshot(aces=[ace(EVERYONE, 0x40000)]))
    assert 'UNTRUSTED_DELETE_CHILD_OR_CONTROL' in evaluate_ancestor(snapshot(aces=[ace(EVERYONE, 0x10000000)]))
    assert not evaluate_ancestor(snapshot(aces=[ace(EVERYONE, 0x40, inherit_only=True)]))


def test_ancestor_delete_self_requires_create_in_parent_for_rename():
    from client.app.windows_acl_policy import evaluate_ancestor_chain
    child = snapshot(aces=[ace(OTHER, 0x10000)])
    no_create = snapshot(aces=[ace(EVERYONE, 1)])
    create = snapshot(aces=[ace(EVERYONE, 4)])
    assert not evaluate_ancestor_chain([child, no_create])
    assert (0, 'UNTRUSTED_RENAME_AND_CREATE') in evaluate_ancestor_chain([child, create])
    create['aces'][0]['inherit_only'] = True
    assert not evaluate_ancestor_chain([child, create])
    assert evaluate_ancestor_chain([child, snapshot(aces=[ace(EVERYONE, 0x40000)])])


def test_ancestor_ignores_inherit_only_control_but_never_unknown_aces():
    from client.app.windows_acl_policy import evaluate_ancestor
    assert not evaluate_ancestor(snapshot(aces=[ace(OTHER, 0x1f01ff, inherit_only=True)]))
    assert 'UNSUPPORTED_ACE' in evaluate_ancestor(snapshot(aces=[ace(OTHER, 0, access='unsupported')]))
    assert 'NULL_OR_ABSENT_DACL' in evaluate_ancestor(snapshot(dacl_present=False))


def test_ancestor_rights_are_not_conflated():
    from client.app.windows_acl_policy import ancestor_capabilities, evaluate_ancestor_chain
    for mask in (0x2, 0x10, 0x100):  # create file/write attributes, not delete child
        assert not ancestor_capabilities(snapshot(aces=[ace(OTHER, mask)]))['issues']
    for mask in (0x40, 0x40000, 0x80000, 0x10000000):
        assert ancestor_capabilities(snapshot(aces=[ace(OTHER, mask)]))['issues']
    delete = snapshot(aces=[ace(OTHER, 0x10000)])
    parent = snapshot(aces=[ace(EVERYONE, 0x40000000)])
    assert evaluate_ancestor_chain([delete, parent]) == [(0, 'UNTRUSTED_RENAME_AND_CREATE')]
    delete['aces'][0]['access'] = 'deny'
    assert not evaluate_ancestor_chain([delete, parent])
