from dataclasses import FrozenInstanceError

import pytest

from modules.config_rules import Change


def test_change_contract_is_immutable():
    change = Change(('monitor', 'target'), 'old.exe', 'new.exe', 'set')
    assert change.path == ('monitor', 'target')
    assert change.before == 'old.exe'
    assert change.after == 'new.exe'
    assert change.operation == 'set'
    with pytest.raises(FrozenInstanceError):
        change.operation = 'delete'
