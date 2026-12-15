#!/usr/bin/env python3
"""
Step 9: export cygnet.db + provenance.db, and validate what is written.

Both exports are off by default (build.sh --with-cyg-xml, --with-lmf-xml):

--cyg   writes cygnet.cyg, the whole database as one merged .cyg file,
        validated against docs/cygnet.xsd;
--lmf   writes cygnet.xml (sources in dc:source) and cygnet_small.xml
        (without), each a multi-lexicon WN-LMF 1.4 release (a concepts
        lexicon and one lexicon per language), validated against the DTD.

See cygnet_build.export.
"""

import argparse
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from cygnet_build.export import DTD_PATH, CygExporter, LmfExporter, validate_dtd
from cygnet_build.format import cyg


def _write_lexicon_parts(xml_path: Path, header: str):
    """Yield (lexicon id, part file) for each Lexicon of an exported file,
    each part a document of its own, streamed line by line.  cygnet_build.export
    writes Lexicon start and end tags at two spaces' indentation, one
    element per line group."""
    part = lid = None
    with open(xml_path, encoding='utf-8') as f:
        for line in f:
            if line.startswith('  <Lexicon '):
                lid = line.split('id="', 1)[1].split('"', 1)[0]
                part = open(xml_path.with_name(f'{xml_path.stem}.{lid}.part.xml'), 'w', encoding='utf-8')
                part.write(header)
            if part is not None:
                part.write(line)
            if line.startswith('  </Lexicon>') and part is not None:
                part.write('</LexicalResource>\n')
                part.close()
                yield lid, Path(part.name)
                part = None


def validate(xml_path: Path, dtd_path: Path = DTD_PATH) -> bool:
    """Validate an exported file against the WN-LMF DTD, one Lexicon at a time.

    libxml2 (xmlstarlet and lxml alike) reports spurious duplicate IDs, or
    crashes, on a document with millions of IDs, so each Lexicon is
    validated as a document of its own: its IDREFs all point inside it
    (a Sense at its lexicon's own Synsets, a relation at its lexicon's
    elements), and Requires@ref is plain text.  The DOCTYPE is pointed at
    the local DTD so nothing is fetched.

    Args:
        xml_path: The file to check.
        dtd_path: The DTD.

    Returns:
        Whether every lexicon is valid; problems are printed.
    """
    header = (f'<?xml version="1.0" encoding="UTF-8"?>\n'
              f'<!DOCTYPE LexicalResource SYSTEM "{dtd_path.resolve()}">\n'
              f'<LexicalResource xmlns:dc="https://globalwordnet.github.io/schemas/dc/">\n')
    ok = True
    n = 0
    for lid, part in _write_lexicon_parts(xml_path, header):
        n += 1
        try:
            if shutil.which('xmlstarlet'):
                result = subprocess.run(
                    ['xmlstarlet', 'val', '--embed', '--err', str(part)],
                    capture_output=True, text=True, check=False)
                problems = [] if result.returncode == 0 else \
                    (result.stderr or result.stdout).splitlines()[:10]
            else:
                problems = validate_dtd(part, dtd_path)
        finally:
            part.unlink(missing_ok=True)
        if problems:
            ok = False
            print(f'  INVALID lexicon {lid}:')
            for line in problems:
                print(f'    {line}')
    if n == 0:
        ok = False
        print(f'  INVALID: {xml_path.name} has no Lexicon the validator could cut out')
    print(f'  {"valid" if ok else "INVALID"}: {xml_path.name} ({n} lexicons checked)')
    return ok


def export_cyg(db_path: Path, prov_db_path: Path | None, out: Path) -> bool:
    """Write the merged .cyg file and validate it; returns whether it is valid."""
    conn = sqlite3.connect(str(db_path))
    print(f'Writing {out}...')
    counts = CygExporter(conn, prov_db_path).write(out)
    conn.close()
    print('  ' + ', '.join(f'{v:,} {k}' for k, v in counts.items() if v)
          + f' ({out.stat().st_size / 1e6:.1f} MB)')
    print('Validating against docs/cygnet.xsd...')
    problems = cyg.validate(out)
    for line in problems[:20]:
        print(f'    {line}')
    print(f'  {"INVALID" if problems else "valid"}: {out.name}')
    return not problems


def export_lmf(db_path: Path, prov_db_path: Path | None, out_dir: Path) -> bool:
    """Write the two WN-LMF variants and validate them; returns whether
    both are valid."""
    conn = sqlite3.connect(str(db_path))
    full, small = out_dir / 'cygnet.xml', out_dir / 'cygnet_small.xml'
    print(f'Writing {full} and {small}...')
    counts = LmfExporter(conn, prov_db_path).write(full, small)
    conn.close()
    print('  ' + ', '.join(f'{v:,} {k}' for k, v in counts.items())
          + f' ({full.stat().st_size / 1e6:.1f} MB and {small.stat().st_size / 1e6:.1f} MB)')
    print('Validating against the WN-LMF 1.4 DTD...')
    results = [validate(path) for path in (full, small)]   # validate both, then judge
    return all(results)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--web-dir', type=Path, default=Path('web'),
                        help='where cygnet.db and provenance.db are')
    parser.add_argument('--out-dir', type=Path, default=Path('.'),
                        help='where the exports go')
    parser.add_argument('--cyg', action='store_true', help='write cygnet.cyg')
    parser.add_argument('--lmf', action='store_true', help='write cygnet.xml and cygnet_small.xml')
    args = parser.parse_args()
    if not (args.cyg or args.lmf):
        parser.error('nothing to export: give --cyg, --lmf or both')

    db_path = args.web_dir / 'cygnet.db'
    prov_db_path = args.web_dir / 'provenance.db'
    if not db_path.exists():
        print(f'Error: {db_path} not found', file=sys.stderr)
        sys.exit(1)
    prov = prov_db_path if prov_db_path.exists() else None

    ok = True
    if args.cyg:
        ok = export_cyg(db_path, prov, args.out_dir / 'cygnet.cyg') and ok
    if args.lmf:
        ok = export_lmf(db_path, prov, args.out_dir) and ok
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
