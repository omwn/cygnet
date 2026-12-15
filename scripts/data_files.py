"""List the static data files of a build, as its manifest names them.

The web UI reads ``web/data/``: the manifest, the packs (search rows,
concepts, the sense index), a labels file and a definitions file per
language, the ILI index, the relation graph and the list of forms.
A release ships exactly these, as one archive::

    python3 scripts/data_files.py web/data | tar -cf web/data.tar -C web -T -

The list comes from ``manifest.json``, not from the directory, so files
left by an earlier build are not shipped, and a file the manifest names
but the build did not write is an error here, not a broken site later.

Usage:
    python3 scripts/data_files.py [DATA_DIR]
"""

import argparse
import json
import sys
from pathlib import Path


def data_files(data_dir: Path) -> list[Path]:
    """Return the files the page can ask for, from a build's manifest.

    Args:
        data_dir: The static data directory (``web/data``).

    Returns:
        The files' paths, each starting with ``data_dir``.

    Raises:
        FileNotFoundError: If the manifest, or a file it names, is missing.
        ValueError: If the manifest lists no packs: the data is from a
            build before the packs, and the page would not read it.
    """
    manifest = json.loads((data_dir / 'manifest.json').read_text(encoding='utf-8'))
    packs = {name: pack for name, pack in manifest.get('packs', {}).items() if name != 'format'}
    if not packs:
        raise ValueError(f'{data_dir / "manifest.json"} lists no packs')
    names = ['manifest.json', 'ili-index.json']
    for pack in packs.values():
        names += [pack['index'], *pack['files']]
    names += [f'labels/{name}.json' for name in [*manifest.get('labels', []), 'fallback']]
    names += [manifest[key]['file'] for key in ('graph', 'forms') if key in manifest]
    names += [f'definitions/{language}.json' for language in manifest.get('definitions', {})]
    files = [data_dir / name for name in names]
    missing = [str(file) for file in files if not file.is_file()]
    if missing:
        raise FileNotFoundError(f'named by the manifest but not there: {", ".join(missing)}')
    return files


def main() -> None:
    """Print the files, one to a line, relative to the data directory's parent."""
    parser = argparse.ArgumentParser(description='List the static data files of a build.')
    parser.add_argument('data_dir', nargs='?', type=Path,
                        default=Path(__file__).resolve().parent.parent / 'web' / 'data')
    args = parser.parse_args()
    try:
        files = data_files(args.data_dir)
    except (OSError, ValueError) as error:
        sys.exit(f'data_files: {error}')
    for file in files:
        print(file.relative_to(args.data_dir.parent))


if __name__ == '__main__':
    main()
