from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

import backup_view


def _page(runtime):
    import backup_view

    backup_view.render(runtime)


@pytest.mark.parametrize(('problems', 'restore'), [([], False), (['잘못된 아카이브'], False), ([], True)])
def test_uploaded_backup_temporary_copy_is_removed_after_use(tmp_path, monkeypatch, problems, restore):
    checked = []
    restored = []
    monkeypatch.setattr(backup_view, '_archives', lambda: [])
    monkeypatch.setattr(backup_view.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(backup_view.ss, 'running_services', lambda: [] if restore else None)
    uploaded = SimpleNamespace(getbuffer=lambda: b'backup fixture')
    monkeypatch.setattr(backup_view.st, 'file_uploader', lambda *_args, **_kwargs: uploaded)
    monkeypatch.setattr(backup_view.ss, 'check', lambda _root: {
        'runtime_exists': True, 'env_present': [], 'env_empty': [], 'env_missing_vs_example': [],
        'services': {}, 'tasks_missing': [], 'latest_backup': None,
    })
    monkeypatch.setattr(backup_view.ss, 'read_manifest', lambda _path: {'files': [], 'created': '검증용'})

    def verify(path):
        assert path.read_bytes() == b'backup fixture'
        checked.append(path)
        return problems

    def import_archive(path, runtime):
        assert runtime == tmp_path
        assert path.read_bytes() == b'backup fixture'
        restored.append(path)
        return {'restored': 1, 'moved_aside': 0, 'aside': ''}

    monkeypatch.setattr(backup_view.ss, 'verify', verify)
    monkeypatch.setattr(backup_view.ss, 'import_archive', import_archive)
    page = AppTest.from_function(_page, args=(tmp_path,)).run()
    assert not page.exception
    assert bool(page.error) == bool(problems)
    if restore:
        page.text_input(key='backup_phrase').set_value(backup_view.PHRASE).run()
        page.button(key='backup_import').click().run()
        assert not page.exception
        assert len(restored) == 1 and restored[0] in checked
    elif not problems:
        assert page.button(key='backup_import').proto.disabled
    assert checked and all(not path.parent.exists() for path in checked)
