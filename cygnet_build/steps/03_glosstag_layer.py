#!/usr/bin/env python3
"""
Step 3: write the GlossTag layer, bin/cyg/glosstag.cyg, from Step 2's
bin/glosstag.json: the English gloss of each PWN 3.0 concept as GlossTag
has it, its tagged words naming OEWN senses (cygnet_build.glosstag).

* **Concepts.**  A gloss is keyed by its PWN 3.0 synset id, which
  bin/cili.tsv maps to an ILI: it glosses ``cili.<ili>``.
* **Senses.**  Each PWN 3.0 sense key is resolved to an OEWN sense id
  from OEWN's .cyg file (Step 1): the id OEWN makes from the key
  (``necessary%3:00:00::`` -> ``oewn-necessary__3.00.00..``); else, where
  OEWN changed the key, the sense of the key's lemma in the OEWN concept
  of the key's ILI; else the one OEWN sense of the lemma in the key's
  lexicographer file (cygnet_build.glosstag.OewnSenses).  An unresolved
  key is left out.  The merge resolves the ids to its senses once OEWN is
  merged (MergeBuilder.resolve_pending_annotations()).
* **Which gloss.**  The merge keeps a concept's GlossTag gloss before
  CILI's and OEWN's (merge.ENGLISH_GLOSS_PRIORITY).

The counts, and the keys left unresolved and why, are written to
bin/glosstag_log.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cygnet_build.cili import read_cili_tsv
from cygnet_build.format import cyg
from cygnet_build.glosstag import GLOSSTAG_CYG_NAME, OewnSenses, write_glosstag_cyg
from cygnet_build.presynth import read_manifest


def find_oewn(cyg_dir: Path) -> Path | None:
    """OEWN's .cyg file among those Step 1 planned (any, without a
    manifest)."""
    planned = read_manifest(cyg_dir)
    for path in sorted(cyg_dir.iterdir()):
        if not (path.is_file() and cyg.is_cyg(path)) or path.name.startswith('.'):
            continue
        if planned is not None and path.name not in planned:
            continue
        if cyg.read_header(path).id == 'oewn':
            return path
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--glosstag', type=Path, default=Path('bin/glosstag.json'))
    parser.add_argument('--cili', type=Path, default=Path('bin/cili.tsv'))
    parser.add_argument('--cyg-dir', type=Path, default=Path('bin/cyg'))
    parser.add_argument('--log', type=Path, default=Path('bin/glosstag_log.json'))
    args = parser.parse_args()
    oewn_path = find_oewn(args.cyg_dir)
    if oewn_path is None:
        sys.exit(f'No OEWN .cyg file in {args.cyg_dir}: Step 1 must convert OEWN first')
    print(f'  OEWN senses from {oewn_path.name}')
    oewn = OewnSenses.from_cyg(oewn_path)
    data = json.loads(args.glosstag.read_text(encoding='utf-8'))
    print(f"  {len(data['glosses']):,} GlossTag glosses "
          f"(own-pt/glosstag {data.get('commit', '?')[:7]})")
    ili_of = {row.original_id: row.ili for row in read_cili_tsv(args.cili)}
    out = args.cyg_dir / GLOSSTAG_CYG_NAME
    stats, unresolved = write_glosstag_cyg(data['glosses'], data['keys'], ili_of, oewn, out)
    for key, n in sorted(stats.items()):
        print(f'  {key}: {n:,}')
    args.log.write_text(json.dumps({
        'commit': data.get('commit'), 'oewn': oewn_path.name, 'counts': dict(stats),
        'unresolved': [{'key': k.split('\t')[0], 'why': k.split('\t')[1], 'tokens': n}
                       for k, n in unresolved.most_common()],
    }, indent=1, ensure_ascii=False), encoding='utf-8')
    print(f'Written: {out}, {args.log}')


if __name__ == '__main__':
    sys.exit(main())
