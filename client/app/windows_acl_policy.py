"""Консервативная проверка snapshot Windows DACL; не меняет дескриптор."""
import json
import re
import sys
from pathlib import Path

SYSTEM = 'S-1-5-18'
ADMINS = 'S-1-5-32-544'
OWNER_RIGHTS = 'S-1-3-4'
CREATOR_OWNER = 'S-1-3-0'
# FILE_* + стандартные и generic access rights.
READ = 0x00000001 | 0x00000008 | 0x00000080 | 0x00020000 | 0x80000000
WRITE_DELETE = 0x00000002 | 0x00000004 | 0x00000010 | 0x00000040 | 0x00000100 | 0x00010000 | 0x40000000
CHANGE_RIGHTS = 0x00040000 | 0x00080000
GENERIC_ALL = 0x10000000
SID = re.compile(r'^S-1-(?:[0-9]+-)*[0-9]+$')


def evaluate(snapshot):
    current = snapshot.get('current_sid'); owner = snapshot.get('owner_sid')
    if (not isinstance(current, str) or not SID.fullmatch(current) or
            (owner is not None and (not isinstance(owner, str) or not SID.fullmatch(owner)))):
        raise ValueError('invalid SID')
    if any(type(snapshot.get(k)) is not bool for k in ('elevated', 'is_directory', 'dacl_present')):
        raise ValueError('invalid descriptor attributes')
    entries = snapshot.get('aces')
    if not isinstance(entries, list):
        raise ValueError('invalid ACE list')
    trusted_owners = {current, SYSTEM, ADMINS}
    trusted = trusted_owners | {OWNER_RIGHTS}
    issues = []
    if owner is None:
        issues.append('MISSING_OWNER')
    elif owner not in trusted_owners:
        issues.append('UNTRUSTED_OWNER')
    if not snapshot['dacl_present']:
        issues.append('NULL_OR_ABSENT_DACL')
    reads, writes, controls = [], [], []
    for ace in entries:
        if not isinstance(ace, dict):
            raise ValueError('invalid ACE')
        sid = ace.get('sid'); access = ace.get('access'); mask = ace.get('mask')
        flags = ('inherited', 'inherit_only', 'object_inherit', 'container_inherit')
        if ((access != 'unsupported' and (not isinstance(sid, str) or not SID.fullmatch(sid))) or access not in ('allow', 'deny', 'unsupported')
                or type(mask) is not int or not 0 <= mask <= 0xffffffff
                or any(type(ace.get(flag)) is not bool for flag in flags)):
            raise ValueError('invalid ACE fields')
        if access == 'unsupported':
            issues.append('UNSUPPORTED_ACE')
            continue
        if access != 'allow':
            continue  # отказ не используем, чтобы оправдывать опасный allow
        applies_here = not ace['inherit_only']
        propagates = snapshot['is_directory'] and (ace['object_inherit'] or ace['container_inherit'])
        if not (applies_here or propagates):
            continue
        trusted_sid = sid in trusted or (sid == CREATOR_OWNER and ace['inherit_only'] and propagates)
        if trusted_sid:
            continue
        info = {'sid': sid, 'inherited': ace['inherited'], 'inherit_only': ace['inherit_only'],
                'object_inherit': ace['object_inherit'], 'container_inherit': ace['container_inherit']}
        if mask & (READ | GENERIC_ALL): reads.append(info)
        if mask & (WRITE_DELETE | GENERIC_ALL): writes.append(info)
        if mask & (CHANGE_RIGHTS | GENERIC_ALL): controls.append(info)
    if writes: issues.append('UNTRUSTED_WRITE_OR_DELETE')
    if controls: issues.append('UNTRUSTED_CHANGE_PERMISSIONS_OR_OWNER')
    return {**snapshot, 'untrusted_read_aces': reads, 'untrusted_write_delete_aces': writes,
            'untrusted_change_rights_aces': controls, 'issues': sorted(set(issues)), 'acceptable': not issues}


def main():
    source, destination = sys.argv[1:]
    data = json.loads(Path(source).read_text(encoding='utf-8-sig'))
    result = evaluate(data)
    Path(destination).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    print('ACL=ACCEPTABLE' if result['acceptable'] else 'ACL=INCOMPLETE')
    return 0 if result['acceptable'] else 1


def ancestor_capabilities(snapshot):
    """Возможности посторонних для существующего предка; без расчёта effective access.

    Имена SID не объединяем с группами токена; консервативно считаем, что
    права разных недоверенных SID могут принадлежать одному субъекту.
    """
    current = snapshot.get('current_sid'); owner = snapshot.get('owner_sid')
    if not isinstance(current, str) or not SID.fullmatch(current):
        raise ValueError('invalid SID')
    issues = []
    if owner not in {current, SYSTEM, ADMINS}:
        issues.append('UNTRUSTED_OR_MISSING_OWNER')
    if snapshot.get('dacl_present') is not True:
        issues.append('NULL_OR_ABSENT_DACL')
    entries = snapshot.get('aces')
    if not isinstance(entries, list):
        raise ValueError('invalid ACE list')
    delete_self = create_child = False
    for ace in entries:
        access = ace.get('access'); sid = ace.get('sid'); mask = ace.get('mask')
        if access == 'unsupported':
            issues.append('UNSUPPORTED_ACE'); continue
        if (access not in ('allow', 'deny') or not isinstance(sid, str) or not SID.fullmatch(sid)
                or type(mask) is not int or not 0 <= mask <= 0xffffffff
                or type(ace.get('inherit_only')) is not bool):
            raise ValueError('invalid ACE fields')
        if access == 'deny' or ace['inherit_only'] or sid in {current, SYSTEM, ADMINS, OWNER_RIGHTS}:
            continue
        if mask & (0x40 | CHANGE_RIGHTS | GENERIC_ALL):
            issues.append('UNTRUSTED_DELETE_CHILD_OR_CONTROL')
        delete_self |= bool(mask & (0x10000 | GENERIC_ALL))
        create_child |= bool(mask & (0x4 | 0x40000000 | GENERIC_ALL))
    return {'issues': sorted(set(issues)), 'delete_self': delete_self, 'create_child': create_child}


def evaluate_ancestor(snapshot):
    return ancestor_capabilities(snapshot)['issues']


def evaluate_ancestor_chain(snapshots):
    """Предки идут от ближайшего к корню; DELETE объекта опасен с CREATE в его родителе."""
    states = [ancestor_capabilities(snapshot) for snapshot in snapshots]
    issues = [(i, issue) for i, state in enumerate(states) for issue in state['issues']]
    for i in range(len(states) - 1):
        if states[i]['delete_self'] and states[i + 1]['create_child']:
            issues.append((i, 'UNTRUSTED_RENAME_AND_CREATE'))
    return issues


if __name__ == '__main__':
    sys.exit(main())
