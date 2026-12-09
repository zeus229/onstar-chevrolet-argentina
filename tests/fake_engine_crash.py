# Not a test module: subprocess helper, fake transport only.

import importlib.util, os, pathlib, sys, time
spec = importlib.util.spec_from_file_location('crash_client', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
path, phase, action, vin = sys.argv[2:]
c = m.OnStarClient('fake', 'fake', 'fake', 'fake')
c.configure_engine_storage(path)
c._token, c._expires = 'fake', time.monotonic() + 1000
def die(): os._exit(71)
def transport(route, **kw):
    if kw.get('method') == 'POST':
        with open(path + '.fake-posts', 'a') as f:
            f.write('FAKE_POST\n'); f.flush(); os.fsync(f.fileno())
        if phase == 'during_post': die()
        return 202, '{"requestId":"fake-crash-request"}'
    if phase == 'history': die()
    return 200, '{"status":"SUCCESS"}'
c._request = transport
if phase == 'before_reserve': die()
reserve = c._engine_journal.reserve
def reserve_and_die(*args, **kwargs):
    result = reserve(*args, **kwargs)
    if phase == 'after_reserve': die()
    return result
c._engine_journal.reserve = reserve_and_die
remember = c._engine_journal.remember_request
def remember_and_die(*args):
    if phase == 'after_post': die()
    result = remember(*args)
    if phase == 'after_request_id': die()
    return result
c._engine_journal.remember_request = remember_and_die
confirm = c._engine_journal.confirm_provider
def confirm_and_die(*args, **kwargs):
    if phase == 'before_close': die()
    return confirm(*args, **kwargs)
c._engine_journal.confirm_provider = confirm_and_die
c.control(vin, action, engine_start_enabled=True)
die()
