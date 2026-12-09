"""Offline regression/revert simulation for the approved base; no GM transport.

Requires Git history containing BASE. Loads source only; every client has a fake
_request before use. Does not install, authenticate, provision HA, or alter Git.
"""
import ast
from pathlib import Path
import subprocess
import tempfile
import time
import types
from unittest.mock import Mock

BASE = 'd2f0926a9133c1e73364b2593af90e479265782f'
ROOT = Path(__file__).resolve().parents[1]
CLIENT = 'custom_components/onstar_uy/client.py'
VIN = '1G1AA1AA1A1000001'
ACTIONS = ('start_engine', 'cancel_engine_start')


def source_at_base(path):
    return subprocess.check_output(['git', 'show', BASE + ':' + path], cwd=ROOT, text=True)


def load(source):
    module = types.ModuleType('offline_reproduction')
    exec(compile(source, '<offline-source>', 'exec'), module.__dict__)
    return module


def fake_client(module):
    c = module.OnStarClient('fake', 'fake', 'fake', 'fake')
    c._token, c._expires = 'fake', time.monotonic() + 1000
    def transport(path, **kwargs):
        if kwargs.get('method') == 'POST':
            return 202, '{"requestId":"fake-regression"}'
        raise module.OnStarError('Fake history timeout')
    c._request = Mock(side_effect=transport)
    c.login = Mock(side_effect=AssertionError('No real login allowed'))
    return c


def two_attempts(module, c, *, enabled, timeout=180):
    for action in ACTIONS:
        try:
            c.control(VIN, action, timeout=timeout, engine_start_enabled=enabled)
        except module.OnStarError:
            pass
    return sum(call.kwargs.get('method') == 'POST' for call in c._request.call_args_list)


def main():
    old = load(source_at_base(CLIENT))
    new = load((ROOT / CLIENT).read_text())
    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / 'engine.sqlite'
        journal = new.EngineJournal.initialize(path)
        before, after = fake_client(old), fake_client(new)
        after.configure_engine_storage(path)
        assert two_attempts(new, after, enabled=True, timeout=0) == 0
        assert journal.inspect(VIN) == []
        print('Zero total budget: candidate=0 POSTs and no reservation.')
        assert two_attempts(old, before, enabled=True) == 2
        assert two_attempts(new, after, enabled=True) == 1
        print('Timeout then second action: base=2 fake POSTs; candidate=1 fake POST.')
        pending = journal.inspect(VIN)
        # Simulate loading old software only with its pilot kept inaccessible.
        reverted = fake_client(old)
        assert two_attempts(old, reverted, enabled=False) == 0
        assert journal.inspect(VIN) == pending
        replacement = fake_client(new)
        replacement.configure_engine_storage(path)
        assert two_attempts(new, replacement, enabled=True) == 0
        print('Code rollback simulation with pilot disabled: 0 POST; pending retained on return.')
    for file in ('button.py', 'sensor.py', 'binary_sensor.py', 'device_tracker.py'):
        path = 'custom_components/onstar_uy/' + file
        def entities(text):
            tree = ast.parse(text)
            classes = [node.name for node in tree.body if isinstance(node, ast.ClassDef)]
            controls = [ast.literal_eval(node.value) for node in tree.body
                        if isinstance(node, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id == 'CONTROL_BUTTONS' for t in node.targets)]
            return classes, controls
        assert entities(source_at_base(path)) == entities((ROOT / path).read_text()), file
    print('Diego entity classes and control definitions retained (4 platforms).')


if __name__ == '__main__':
    main()
