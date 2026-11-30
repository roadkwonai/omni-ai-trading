"""Launch the official Codex browser login for the AI search profile."""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import config_store

from src.config.paths import get_runtime_root

LOGIN_TIMEOUT = 180
ENVIRONMENT = ('HOME', 'USER', 'LOGNAME', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR')


def codex_home() -> Path:
    return get_runtime_root() / 'nhplug' / 'ai-search-codex'


def use_codex_home() -> bool:
    profile = codex_home()
    return not profile.is_symlink() and (profile / '.active').is_file()


def login_codex(binary: str, env: dict[str, str]) -> None:
    """Run Codex OAuth without changing the user's regular Codex profile."""
    if os.name != 'posix':
        raise ValueError('이 운영체제에서는 공식 Codex CLI에서 직접 로그인하세요.')
    from src import file_lock

    profile = codex_home()
    try:
        if profile.is_symlink():
            raise ValueError('AI 검색 로그인 저장 위치를 확인하세요.')
        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        profile.chmod(0o700)
        lock_path = profile / '.login.lock'
        flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
        lock_fd = os.open(lock_path, flags, 0o600)
        with os.fdopen(lock_fd, 'r+', encoding='utf-8') as lock:
            try:
                file_lock.lock(lock, blocking=False)
            except BlockingIOError:
                raise ValueError('이미 Codex 로그인을 진행하고 있습니다.') from None

            child_env = {key: env[key] for key in ENVIRONMENT if key in env}
            args = [str(binary), '-c', 'cli_auth_credentials_store="file"',
                    '-c', 'forced_login_method="chatgpt"', 'login']
            try:
                with tempfile.TemporaryDirectory(prefix='.login-', dir=profile) as login_dir:
                    child_env['CODEX_HOME'] = login_dir
                    result = subprocess.run(
                        args, cwd=login_dir, env=child_env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=LOGIN_TIMEOUT, check=False,
                    )
                    source = Path(login_dir) / 'auth.json'
                    if result.returncode or source.is_symlink() or not source.is_file():
                        raise ValueError('Codex 로그인을 완료하지 못했습니다. 다시 시도하세요.')
                    config_store.write_text(profile / 'config.toml', 'cli_auth_credentials_store = "file"\n')
                    source.chmod(0o600)
                    config_store.replace(source, profile / 'auth.json')
                    config_store.sync_folder(profile)
                    config_store.write_text(profile / '.active', 'active')
            except subprocess.TimeoutExpired:
                raise ValueError('Codex 로그인 시간이 초과되었습니다. 다시 시도하세요.') from None
    except OSError as exc:
        raise ValueError('Codex 로그인 프로그램을 실행하지 못했습니다.') from exc
