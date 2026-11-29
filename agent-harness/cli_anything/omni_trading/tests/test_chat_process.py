import os
import subprocess
import sys
import time

import pytest

from cli_anything.omni_trading.core.chat_process import ProcessLimit, run_cli

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='process group monitoring requires POSIX')


def execute(tmp_path, script, *, max_output=8192, max_rss=500_000_000, timeout=4):
    return run_cli([sys.executable, '-c', script], input_text='안녕', cwd=tmp_path,
                   env=dict(os.environ), timeout=timeout, max_output=max_output, max_rss=max_rss)


def test_normal_output_preserves_stdout_stderr_and_input(tmp_path):
    result = execute(tmp_path, 'import sys,time; print(sys.stdin.read()); print("진단", file=sys.stderr); time.sleep(0.2)')
    assert result.returncode == 0
    assert result.stdout == '안녕\n' and result.stderr == '진단\n'


@pytest.mark.parametrize('fd', [1, 2])
def test_output_burst_is_stopped_while_process_is_running(tmp_path, fd):
    marker = tmp_path / 'finished'
    script = f'import os,time; os.write({fd},b"x"*100_000); time.sleep(0.3); open({str(marker)!r},"w").close()'
    with pytest.raises(ProcessLimit) as error:
        execute(tmp_path, script)
    assert error.value.kind == 'output'
    assert not marker.exists()


def test_resident_memory_of_a_child_is_counted(tmp_path):
    script = ('import subprocess,sys,time; '
              'subprocess.Popen([sys.executable,"-c","import time; x=bytearray(100_000_000); time.sleep(5)"]); '
              'time.sleep(5)')
    with pytest.raises(ProcessLimit) as error:
        execute(tmp_path, script, max_rss=60_000_000)
    assert error.value.kind == 'memory'


def test_output_limit_applies_to_both_streams_together(tmp_path):
    script = 'import os,time; os.write(1,b"a"*5000); os.write(2,b"b"*5000); time.sleep(1)'
    with pytest.raises(ProcessLimit) as error:
        execute(tmp_path, script)
    assert error.value.kind == 'output'


def test_timeout_kills_group_with_inherited_pipe(tmp_path):
    marker = tmp_path / 'late'
    child = f'import time; time.sleep(1); open({str(marker)!r},"w").close()'
    script = f'import subprocess,sys; subprocess.Popen([sys.executable,"-c",{child!r}])'
    with pytest.raises(subprocess.TimeoutExpired):
        execute(tmp_path, script, timeout=0.3)
    time.sleep(1.1)
    assert not marker.exists()


def test_missing_monitor_fails_closed(tmp_path, monkeypatch):
    from cli_anything.omni_trading.core import chat_process

    def fail(*args, **kwargs):
        raise ProcessLimit('monitor')

    monkeypatch.setattr(chat_process, 'group_rss', fail)
    with pytest.raises(ProcessLimit) as error:
        execute(tmp_path, 'import time; time.sleep(1)')
    assert error.value.kind == 'monitor'


def test_process_without_a_resident_sample_is_rejected(tmp_path, monkeypatch):
    from cli_anything.omni_trading.core import chat_process

    monkeypatch.setattr(chat_process, 'group_rss', lambda *args, **kwargs: 0)
    with pytest.raises(ProcessLimit) as error:
        execute(tmp_path, 'import time; time.sleep(0.2)')
    assert error.value.kind == 'monitor'
