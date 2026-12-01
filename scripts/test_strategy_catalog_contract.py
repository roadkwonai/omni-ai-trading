"""CI contract for the public strategy index. Owner modules are parsed without importing runners."""
import ast
from pathlib import Path

from ro import SCRIPTS
from strategy_catalog import CATALOG, ENTRY_SOURCE_FLOW, FLOWS, READONLY_EXCLUSIONS, READONLY_FLOW, index_markdown
from strategy_settings import DEFAULTS
from trading_ledger import ENTRY_SOURCES, EVENT_TYPES

ROOT = Path(__file__).resolve().parents[1]


def test_catalog_source_contracts():
    assert len(CATALOG) == len(FLOWS), 'duplicate strategy ID'
    assert ENTRY_SOURCE_FLOW.keys() == ENTRY_SOURCES, 'link each order source to a strategy ID'
    assert not READONLY_FLOW.keys() & READONLY_EXCLUSIONS.keys()
    assert all(READONLY_EXCLUSIONS.values())
    assert {Path(name).stem for name in SCRIPTS} == READONLY_FLOW.keys() | READONLY_EXCLUSIONS.keys(), (
        'link the read-only tool to a strategy ID or explain the exclusion'
    )
    assert set(ENTRY_SOURCE_FLOW.values()) | set(READONLY_FLOW.values()) <= CATALOG.keys()
    assert CATALOG[ENTRY_SOURCE_FLOW['vibe-trading']].retired
    for flow in FLOWS:
        path = ROOT / 'scripts' / f'{flow.owner}.py'
        declarations = {node.name for node in ast.parse(path.read_text(encoding='utf-8')).body
                        if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
        assert flow.entry in declarations, flow.id
        assert set(flow.settings) <= DEFAULTS.keys(), flow.id
        assert set(flow.events) <= EVENT_TYPES, flow.id


def test_strategy_docs_index_matches_catalog():
    document = (ROOT / 'docs/strategy.md').read_text(encoding='utf-8')
    block = document.split('<!-- strategy-catalog:start -->\n', 1)[1].split('\n<!-- strategy-catalog:end -->', 1)[0]
    assert block == index_markdown(), (
        'Regenerate the docs block with PYTHONPATH=scripts python -c '
        '"from strategy_catalog import index_markdown; print(index_markdown())"'
    )


def test_previously_published_ids_remain_addressable():
    import os
    import subprocess

    base = os.environ.get('STRATEGY_CATALOG_BASE')
    if not base:
        return
    common = subprocess.check_output(['git', 'merge-base', base, 'HEAD'], cwd=ROOT, text=True).strip()
    previous = subprocess.run(['git', 'show', f'{common}:scripts/strategy_catalog.py'], cwd=ROOT, text=True,
                              capture_output=True)
    if previous.returncode != 0:
        # The first PR that adds the catalog has no earlier IDs to preserve.
        path = subprocess.check_output(
            ['git', 'ls-tree', '--name-only', common, 'scripts/strategy_catalog.py'], cwd=ROOT, text=True)
        assert not path
        return
    ids = {node.args[0].value for node in ast.walk(ast.parse(previous.stdout))
           if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'Flow'
           and node.args and isinstance(node.args[0], ast.Constant)}
    assert ids <= CATALOG.keys(), f'Mark removed flows as retired and retain their IDs: {ids - CATALOG.keys()}'
