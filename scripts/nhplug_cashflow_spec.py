"""Install NH's read-only deposit/withdrawal operation in the local MCP specification."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import tempfile

SPEC = Path(__file__).with_name('nhplug-cashflow.openapi.json')


def install(root):
    specs = Path(root) / 'specs'
    if not specs.is_dir():
        raise FileNotFoundError('NH MCP specification directory is unavailable')
    target = specs / 'common-cashflow.openapi.json'
    content = SPEC.read_bytes()
    if target.is_file() and target.read_bytes() == content:
        return target
    with tempfile.NamedTemporaryFile(dir=specs, prefix='.cashflow-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='NH MCP installation directory')
    args = parser.parse_args()
    print(install(args.root))


if __name__ == '__main__':
    main()
