#!/usr/bin/env python3
"""Step 6 (build.sh --with-lmf only): finish each source's cleaned WN-LMF
file and package it for download.

Step 1 wrote each cleaned file (bin/cygnets_presynth/<id>-<version>.xml)
with the fixes it can make from that source alone: the clean licence and
language code, a partOfSpeech for a synset or entry that has none.  This
step removes the hyponymy relations the merge (Step 5) removed, which are
known only after it (cygnet_build.lmf_fix):

* those joining concepts of two classes
  (bin/cygnets_presynth/cross_class_hyponymy.json);
* those closing a cycle, and those skipped as the reverse of an earlier
  file's (bin/relation_conflicts.json).

Nothing else changes: relation types keep the source's names (none is
renamed or dropped), and synsets and entries keep the source's
partOfSpeech (the merge's classes are not carried back).  The
finished files go to bin/lmf/ (with their logs, the cleaning log plus
``merge_fixes``), and each is packaged as web/lmf/<id>-<version>.tar.gz for
download from the web UI (cygnet_build.package).  The archives are not part
of a Cygnet release.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cygnet_build.lmf_fix import fix_all, read_merge_fixes
from cygnet_build.package import package_all
from cygnet_build.presynth import CLASS_REPORT_NAME, SOURCES_NAME


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--presynth-dir', type=Path, default=Path('bin/cygnets_presynth'),
                        help="Step 1's cleaned files, logs and sources.json")
    parser.add_argument('--conflicts', type=Path, default=Path('bin/relation_conflicts.json'),
                        help="the merge's record of the relations it removed or skipped")
    parser.add_argument('--lmf-dir', type=Path, default=Path('bin/lmf'),
                        help='where the finished WN-LMF files go')
    parser.add_argument('--extras-dir', type=Path, default=Path('bin/raw_wns/extras'))
    parser.add_argument('--out-dir', type=Path, default=Path('web/lmf'),
                        help='where the archives go')
    args = parser.parse_args()
    if not (args.presynth_dir / SOURCES_NAME).exists():
        print(f'  No {SOURCES_NAME} in {args.presynth_dir}: run Step 1 first')
        return 1
    class_report = args.presynth_dir / CLASS_REPORT_NAME
    for record in (class_report, args.conflicts):
        if not record.exists():
            print(f'  Warning: no {record}: run Step 5 first; its fixes are not applied')
    fixes = read_merge_fixes(class_report, args.conflicts)
    written, kept = fix_all(args.presynth_dir, args.lmf_dir, fixes)
    print(f'  {written} cleaned WN-LMF file(s) finished, {kept} up to date, in {args.lmf_dir}')
    written, kept, removed = package_all(args.presynth_dir, args.extras_dir, args.out_dir,
                                         args.lmf_dir)
    print(f'  {written} archive(s) written, {kept} up to date, {removed} stale removed, in {args.out_dir}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
