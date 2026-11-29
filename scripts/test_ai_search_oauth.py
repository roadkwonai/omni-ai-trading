"""Codex OAuth stays within the search profile and handles failed attempts."""
import fcntl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

import ai_search_oauth as oauth


@pytest.fixture
def profile(tmp_path, monkeypatch):
    root = tmp_path / 'runtime'
    monkeypatch.setattr(oauth, 'get_runtime_root', lambda: root)
    return root / 'nhplug' / 'ai-search-codex'


def test_login_uses_isolated_profile_and_never_passes_secret_environment(profile, monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        (Path(kwargs['env']['CODEX_HOME']) / 'auth.json').write_text('{}')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(oauth.subprocess, 'run', run)
    oauth.login_codex('/usr/bin/codex', {'HOME': '/home/user', 'PATH': '/usr/bin', 'OPENAI_API_KEY': 'private'})
    args, options = calls[0]
    assert args == ['/usr/bin/codex', '-c', 'cli_auth_credentials_store="file"',
                    '-c', 'forced_login_method="chatgpt"', 'login']
    assert Path(options['env']['CODEX_HOME']).parent == profile
    assert options['cwd'] == options['env']['CODEX_HOME']
    assert (profile / 'auth.json').read_text() == '{}'
    assert 'OPENAI_API_KEY' not in options['env']
    assert options['stdin'] == options['stdout'] == options['stderr'] == subprocess.DEVNULL
    assert options['timeout'] == oauth.LOGIN_TIMEOUT
    assert profile.stat().st_mode & 0o777 == 0o700
    assert (profile / '.login.lock').stat().st_mode & 0o777 == 0o600
    assert oauth.use_codex_home()


@pytest.mark.parametrize('failure', [
    subprocess.TimeoutExpired('codex', 180),
    OSError('secret detail'),
    subprocess.CalledProcessError(1, 'codex', stderr='secret detail'),
])
def test_failures_do_not_expose_output_or_leave_lock_held(profile, monkeypatch, failure):
    def failed(*args, **kwargs):
        raise failure

    monkeypatch.setattr(oauth.subprocess, 'run', failed)
    if isinstance(failure, subprocess.CalledProcessError):
        # check=False makes an unsuccessful exit a result.
        monkeypatch.setattr(oauth.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=1))
    with pytest.raises(ValueError) as error:
        oauth.login_codex('/usr/bin/codex', {})
    assert 'secret' not in str(error.value)
    assert not oauth.use_codex_home()
    with open(profile / '.login.lock', 'r+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_concurrent_login_is_rejected(profile, monkeypatch):
    started, finish = Event(), Event()

    def wait(*args, **kwargs):
        started.set()
        assert finish.wait(5)
        (Path(kwargs['env']['CODEX_HOME']) / 'auth.json').write_text('{}')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(oauth.subprocess, 'run', wait)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(oauth.login_codex, '/usr/bin/codex', {})
        try:
            assert started.wait(5)
            with pytest.raises(ValueError, match='이미 Codex'):
                oauth.login_codex('/usr/bin/codex', {})
        finally:
            finish.set()
        first.result(timeout=5)


def test_symlinked_profile_does_not_modify_target(tmp_path, profile):
    target = tmp_path / 'target'
    target.mkdir()
    profile.parent.mkdir(parents=True)
    profile.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match='저장 위치'):
        oauth.login_codex('/usr/bin/codex', {})
    assert list(target.iterdir()) == []



def test_unsuccessful_relogin_keeps_active_selection(profile, monkeypatch):
    profile.mkdir(parents=True)
    (profile / '.active').write_text('active')
    (profile / 'auth.json').write_text('existing')
    monkeypatch.setattr(oauth.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=1))
    with pytest.raises(ValueError):
        oauth.login_codex('/usr/bin/codex', {})
    assert oauth.use_codex_home()
    assert (profile / 'auth.json').read_text() == 'existing'
