#!/usr/bin/env python3
"""
Step 2: extract the sense-tagged glosses of GlossTag (the Princeton WordNet
Gloss Corpus as continued by own-pt, ``bin/glosstag/annotation-??.jl``,
downloaded by build.sh at a pinned commit) to ``bin/glosstag.json``, for
Step 3.

For each PWN 3.0 synset, its gloss without the examples, and the spans of
the gloss's tagged words, each with a PWN 3.0 sense key
(cygnet_build.glosstag.extract()); and the sense key of every member of
every synset, with its synset, which Step 3 needs for keys OEWN changed::

    {"commit": "...",
     "glosses": {"01001689-a": {"text": "capable of reproducing",
                                "spans": [[0, 7, "capable%3:00:00::"], ...]}},
     "keys": {"fertile%3:00:00::": "01001689-a", ...}}
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cygnet_build.glosstag import GLOSSTAG_COMMIT, GLOSSTAG_DIR, extract_corpus, manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--glosstag-dir', type=Path, default=GLOSSTAG_DIR)
    parser.add_argument('--out', type=Path, default=Path('bin/glosstag.json'))
    args = parser.parse_args()
    files = [args.glosstag_dir / name for name in sorted(manifest())]
    missing = [f.name for f in files if not f.exists()]
    if missing:
        sys.exit(f'GlossTag files missing from {args.glosstag_dir}: {", ".join(missing[:5])}'
                 f'{" ..." if len(missing) > 5 else ""} (run build.sh without --build-only)')
    glosses, keys, counts = extract_corpus(files)
    for key, n in counts.items():
        print(f'  {key}: {n:,}')
    args.out.write_text(json.dumps({'commit': GLOSSTAG_COMMIT, 'glosses': glosses, 'keys': keys},
                                   ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(f'Written: {args.out}')


if __name__ == '__main__':
    sys.exit(main())
