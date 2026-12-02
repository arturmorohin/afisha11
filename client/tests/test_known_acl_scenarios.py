"""Синтетическое воспроизведение описаний, не чтение ACL Windows."""
from pathlib import Path

import pytest

from client.app import config, windows_security
from client.app.windows_acl_policy import evaluate, evaluate_ancestor_chain

# Условные SID; они не являются SID пользователя или неизвестного субъекта.
USER = 'S-1-5-21-101-102-103-1001'
OTHER = 'S-1-5-21-101-102-103-1002'
SYSTEM = 'S-1-5-18'
ADMINS = 'S-1-5-32-544'
FULL = 0x1F01FF


def ace(sid, mask, *, inherited=True, inherit_only=False):
    return {'sid': sid, 'mask': mask, 'access': 'allow', 'inherited': inherited,
            'inherit_only': inherit_only, 'object_inherit': True, 'container_inherit': True}


def descriptor(extra=None, *, owner=ADMINS, elevated=False):
    entries = [ace(SYSTEM, FULL), ace(ADMINS, FULL), ace(USER, FULL)]
    if extra is not None:
        entries.append(extra)
    return {'current_sid': USER, 'owner_sid': owner, 'elevated': elevated,
            'is_directory': True, 'dacl_present': True, 'aces': entries}


def test_described_test_directory_four_inherited_full_control_entries():
    # Пользователь описал отдельный test_directory, а не дескриптор профиля.
    test_directory = descriptor(ace(OTHER, FULL), elevated=True)
    result = evaluate(test_directory)
    assert not result['acceptable']
    assert set(result['issues']) == {'UNTRUSTED_WRITE_OR_DELETE', 'UNTRUSTED_CHANGE_PERMISSIONS_OR_OWNER'}
    assert evaluate_ancestor_chain([test_directory]) == [(0, 'UNTRUSTED_DELETE_CHILD_OR_CONTROL')]


@pytest.mark.parametrize('mask', [0x40, 0x40000, 0x80000, 0x10000000],
                         ids=['delete-child', 'write-dacl', 'write-owner', 'generic-all'])
def test_profile_ancestor_matches_old_reject_and_blocks_actual_configstore(monkeypatch, tmp_path, mask):
    # Каждая маска — независимый искусственный вариант причины старого
    # CONSERVATIVE_ACL_REJECT. Ни фактический SID, ни конкретный бит не известны.
    profile = tmp_path / 'profile'; profile.mkdir()
    target = profile / 'afisha11-run-demo' / 'work' / 'settings' / 'client.json'
    target.parent.mkdir(parents=True); original = '{"server_url":"https://example.test"}\n'
    target.write_text(original, encoding='utf8')
    blocked_profile = descriptor(ace(OTHER, mask))
    safe = descriptor()
    monkeypatch.setattr(config, '_on_windows', lambda: True)
    monkeypatch.setattr(windows_security, 'current_identity', lambda: (USER, False))
    monkeypatch.setattr(windows_security, 'snapshot',
                        lambda path, user=None, elevated=None: blocked_profile if Path(path) == profile else safe)
    store = config.ConfigStore(target)
    assert store.load() == ''
    with pytest.raises(OSError, match='UNTRUSTED_DELETE_CHILD_OR_CONTROL'):
        store.save('https://different.example.test')
    assert target.read_text(encoding='utf8') == original
    assert sorted(p.name for p in target.parent.iterdir()) == ['client.json']


def test_safe_new_root_does_not_override_a_hostile_parent():
    protected_new_root = descriptor()
    profile = descriptor(ace(OTHER, 0x40))
    assert evaluate(protected_new_root)['acceptable']
    assert evaluate_ancestor_chain([protected_new_root, profile]) == [(1, 'UNTRUSTED_DELETE_CHILD_OR_CONTROL')]


def test_non_control_write_is_not_ancestor_replace_by_itself():
    # Возможное, но НЕ известное состояние AppData\u005cLocal: старый venv аудит
    # отвергал запись; новый анализ предка не приравнивает её к DELETE_CHILD.
    sample = descriptor(ace(OTHER, 0x2))
    assert not evaluate(sample)['acceptable']
    assert evaluate_ancestor_chain([sample]) == []


def legacy_artifact_rejects_direct_control(entry):
    # Точная ветвь старого artifact-stage.ps1 для CommonAce allow, SID и флагов.
    if entry['access'] != 'allow' or entry['inherit_only'] or entry['sid'] in {USER, SYSTEM, ADMINS, 'S-1-3-4'}:
        return False
    return bool(entry['mask'] & (0x10000000 | 0x40 | 0x40000 | 0x80000))


@pytest.mark.parametrize('mask', [0x40, 0x40000, 0x80000, 0x10000000, FULL, 0x2, 0x10000])
def test_legacy_artifact_control_predicate_matches_current_ancestor(mask):
    entry = ace(OTHER, mask)
    current = bool(evaluate_ancestor_chain([descriptor(entry)]))
    assert current == legacy_artifact_rejects_direct_control(entry)


def test_configstore_protected_chain_roundtrip(monkeypatch, tmp_path):
    # Условная безопасная цепочка: другой сценарий, не утверждение про ПК пользователя.
    monkeypatch.setattr(config, '_on_windows', lambda: True)
    monkeypatch.setattr(windows_security, 'current_identity', lambda: (USER, False))
    monkeypatch.setattr(windows_security, 'snapshot', lambda *args, **kwargs: descriptor())
    monkeypatch.setattr(windows_security, 'create_private_directory', lambda path: Path(path).mkdir())
    store = config.ConfigStore(tmp_path / 'new-settings' / 'client.json')
    store.save('https://example.test')
    assert store.load() == 'https://example.test'
