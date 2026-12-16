"""The merge's hyponymy removals, applied to the cleaned WN-LMF files (Step 6).

Step 1 writes each source's cleaned WN-LMF file (``build.sh --with-lmf``)
with the fixes it can make from that source alone (cygnet_build.clean):
the clean licence and language code, a partOfSpeech inferred for a synset
or entry that has none.  The merge (Step 5) also removes hyponymy
relations, which is known only once every source is merged, and records
them under each source's own synset ids:

* ``cross_class_hyponymy.json``, beside the cleaning logs: each hyponymy
  relation it removed because it joins concepts of two classes, with
  ``ids``, the synset ids of its two concepts in every source that has
  both (so each source's copy of the relation goes);
* ``bin/relation_conflicts.json``: the hyponymy relations removed because
  they closed a cycle (``cycles``), and those skipped because a file merged
  before has the reverse (``reversed_relations``), with ``src_ids`` and
  ``tgt_ids`` in the source that stated them.

The merge also removes the transitive hyponymy relations of the combined
graph (``transitive`` in ``relation_conflicts.json``).  A cleaned file
follows the same rule over its own relations: once the relations above are
out, a hyponymy relation whose two synsets a longer hyponymy path of the
file itself joins is left out too (LmfFixer._reduce()).  A relation
redundant only through another wordnet's relations stays in the file.

:func:`fix_lmf` leaves those relations out of a cleaned file: a
``SynsetRelation`` whose type the relation registry maps into
``hyponym_of`` (``hypernym``, ``instance_hypernym``, their inverses ...)
between two such synsets, and the file's own transitive ones.  Nothing
else changes: no relation type is renamed or dropped, and no synset or entry takes the class the merge gave
its concept (the source's partOfSpeech letters stay).  A file this changes
gets the ``.cyg-lmf`` version suffix if Step 1 did not give it one, and a
member's ``Requires`` follows its concepts lexicon's version.  What was
removed is added to a copy of the cleaning log, under ``merge_fixes``.
"""

from __future__ import annotations

import filecmp
import json
import shutil
from collections import defaultdict
from collections.abc import Collection, Mapping
from pathlib import Path

from lxml import etree

from cygnet_build.clean import CHANGED_SUFFIX, source_version
from cygnet_build.lmf import (
    DC_NS,
    DOCTYPE,
    LEXICON_TAGS,
    PARSER_OPTIONS,
    XML_DECL,
    iter_lmf,
    serialize,
    shorten_uri,
    start_tag,
)
from cygnet_build.multilex import DC_NAMESPACES, dc_attr, open_xml
from cygnet_build.presynth import log_path, read_sources
from cygnet_build.relations import registry

# How many removals a log lists (all are counted).
LOG_LIMIT = 1000
_HYPONYM_TYPES = frozenset(registry().subtree('concept', 'hyponym_of'))


def read_merge_fixes(class_report: Path | None, conflicts: Path | None
                     ) -> dict[str, dict[tuple[str, str], str]]:
    """The hyponymy relations the merge removed, by resource (lexicon id).

    Args:
        class_report: ``cross_class_hyponymy.json`` (Step 5); None or a
            missing file gives none of its removals.
        conflicts: ``relation_conflicts.json`` (Step 5); likewise.

    Returns:
        {lexicon id: {(hyponym synset id, hypernym synset id): why}}, where
        why is 'cross_class', 'cycle' or 'reversed'.
    """
    removed: dict[str, dict[tuple[str, str], str]] = defaultdict(dict)
    if class_report is not None and class_report.exists():
        report = json.loads(class_report.read_text(encoding='utf-8'))
        for changes in report.values():
            for relation in changes.get('removed', []):
                for code, ends in relation.get('ids', {}).items():
                    for src in ends.get('source', []):
                        for tgt in ends.get('target', []):
                            removed[code][(src, tgt)] = 'cross_class'
    if conflicts is not None and conflicts.exists():
        records = json.loads(conflicts.read_text(encoding='utf-8'))
        for key, code_key, why in (('cycles', 'xml_stem', 'cycle'),
                                   ('reversed_relations', 'resource_id', 'reversed')):
            for rec in records.get(key, []):
                if rec.get('kind', 'concept') != 'concept' or rec.get('rel') not in _HYPONYM_TYPES:
                    continue
                for src in rec.get('src_ids', []):
                    for tgt in rec.get('tgt_ids', []):
                        removed[rec[code_key]].setdefault((src, tgt), why)
    return dict(removed)


def hyponymy_pair(synset: str, rel: etree._Element) -> tuple[str, str] | None:
    """(hyponym, hypernym) of a SynsetRelation whose type the relation
    registry maps into hyponym_of, or None for any other relation."""
    resolved = rel.get('relType') or ''
    if resolved == 'other':
        resolved = shorten_uri(dc_attr(rel, 'type') or '')
    mapping = registry().map_lmf('concept', resolved)
    if mapping is None or mapping.name not in _HYPONYM_TYPES:
        return None
    target = rel.get('target') or ''
    return (target, synset) if mapping.flip else (synset, target)


def has_longer_path(hypernyms: Mapping[str, Collection[str]], src: str, tgt: str) -> bool:
    """Whether *tgt* is reachable from *src* by two or more edges."""
    stack = [up for up in hypernyms.get(src, ()) if up != tgt]
    seen = set(stack)
    while stack:
        here = stack.pop()
        for up in hypernyms.get(here, ()):
            if up == tgt:
                return True
            if up not in seen:
                seen.add(up)
                stack.append(up)
    return False


class LmfFixer:
    """Leaves the merge's removed hyponymy relations out of one cleaned
    WN-LMF file; see the module docstring."""

    def __init__(self, source: Path, removed: Mapping[str, Mapping[tuple[str, str], str]],
                 versions: Mapping[str, str] | None = None) -> None:
        """Set up a fixer.

        Args:
            source: The cleaned WN-LMF file (Step 1).
            removed: The merge's removals by lexicon id (read_merge_fixes());
                those of every lexicon in the file apply.
            versions: Lexicon id -> the version its fixed file carries, for
                a member's ``Requires`` (its concepts lexicon is fixed first).
        """
        self.source = Path(source)
        self.removed_by_lexicon = removed
        self.versions = dict(versions or {})
        self.dc_ns = DC_NS
        self.removed: dict[tuple[str, str], str] = {}
        self.drop: dict[tuple[str, str, str], str] = {}   # (synset, relType, target) -> why
        self.requires_changed = False
        self.log: dict = {'hyponymy_removed': {'cross_class': 0, 'cycle': 0, 'reversed': 0,
                                               'transitive': 0},
                          'removed': []}

    @property
    def changed(self) -> bool:
        """Whether the file changes."""
        return bool(self.drop) or self.requires_changed

    def _index(self) -> None:
        """Pass 1: the lexicons' removals, and the relations they take out."""
        with open_xml(self.source) as f:
            for _event, root in etree.iterparse(f, events=('start',), **PARSER_OPTIONS):
                for ns in DC_NAMESPACES:
                    if ns in root.nsmap.values():
                        self.dc_ns = ns
                break
        kept: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
        for event, elem in iter_lmf(self.source, (*LEXICON_TAGS, 'Requires', 'Synset')):
            if event == 'start':
                if elem.tag in LEXICON_TAGS:
                    self.removed.update(self.removed_by_lexicon.get(elem.get('id') or '', {}))
                continue
            if elem.getparent() is None or elem.getparent().tag not in LEXICON_TAGS:
                continue
            if elem.tag == 'Requires':
                wanted = self.versions.get(elem.get('ref') or '')
                if wanted is not None and wanted != elem.get('version'):
                    self.requires_changed = True
                continue
            sid = elem.get('id') or ''
            for rel in elem.iterchildren('SynsetRelation'):
                pair = hyponymy_pair(sid, rel)
                if pair is None:
                    continue
                key = (sid, rel.get('relType') or '', rel.get('target') or '')
                why = self.removed.get(pair)
                if why is None:
                    kept.setdefault(pair, []).append(key)
                elif key not in self.drop:
                    self._drop(key, why)
        self._reduce(kept)

    def _drop(self, key: tuple[str, str, str], why: str) -> None:
        """Leave out one SynsetRelation, and log it."""
        self.drop[key] = why
        self.log['hyponymy_removed'][why] += 1
        if len(self.log['removed']) < LOG_LIMIT:
            self.log['removed'].append({'synset': key[0], 'relType': key[1],
                                        'target': key[2], 'why': why})

    def _reduce(self, kept: Mapping[tuple[str, str], list[tuple[str, str, str]]]) -> None:
        """Leave out the file's transitive hyponymy relations: those whose
        two synsets a longer path of the file's own remaining hyponymy
        relations (of any type of the family) also joins.

        The merge reduces the combined graph of every wordnet
        (MergeBuilder.remove_transitive_hyponymy()); a cleaned file follows
        the same rule over its own relations only, once the merge's other
        removals are out, so a relation redundant only through another
        wordnet stays.  The relations are taken one at a time, each against
        the graph less those already removed, so nothing the file's
        hierarchy connects is disconnected, even if it has a cycle.

        Args:
            kept: {(hyponym, hypernym): the SynsetRelations stating it} for
                every hyponymy relation not otherwise removed.
        """
        hypernyms: dict[str, set[str]] = defaultdict(set)
        for src, tgt in kept:
            hypernyms[src].add(tgt)
        for src in sorted(hypernyms):
            for tgt in sorted(hypernyms[src]):
                if len(hypernyms[src]) > 1 and has_longer_path(hypernyms, src, tgt):
                    hypernyms[src].discard(tgt)
                    for key in kept[(src, tgt)]:
                        self._drop(key, 'transitive')

    def _lexicon_start(self, elem: etree._Element) -> str:
        header = etree.Element(elem.tag, nsmap={'dc': self.dc_ns})
        for key, value in elem.attrib.items():
            header.set(key, value)
        version = header.get('version') or ''
        if self.changed and not version.endswith(CHANGED_SUFFIX):
            version = source_version(version) + CHANGED_SUFFIX
            header.set('version', version)
        self.versions[header.get('id') or ''] = version
        return start_tag(header)

    def write(self, output: Path) -> dict:
        """Write the fixed file.

        Args:
            output: Where it goes.

        Returns:
            What was done (the log's ``merge_fixes``), with ``changed``.
        """
        self._index()
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        if not self.changed:
            with open_xml(self.source) as src, open(output, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            for lexicon in _lexicon_versions(self.source):
                self.versions.setdefault(*lexicon)
            return {'changed': False, **self.log}
        tmp = output.with_name(output.name + '.part')
        with open(tmp, 'w', encoding='utf-8', newline='') as out:
            out.write(f'{XML_DECL}\n{DOCTYPE}\n<LexicalResource xmlns:dc="{self.dc_ns}">\n')
            for event, elem in iter_lmf(self.source, (*LEXICON_TAGS, 'Requires', 'LexicalEntry',
                                                      'Synset', 'SyntacticBehaviour')):
                if event == 'start':
                    if elem.tag in LEXICON_TAGS:
                        out.write(self._lexicon_start(elem))
                    continue
                if elem.tag in LEXICON_TAGS:
                    out.write(f'  </{elem.tag}>\n')
                    continue
                if elem.getparent() is None or elem.getparent().tag not in LEXICON_TAGS:
                    continue
                if elem.tag == 'Requires':
                    wanted = self.versions.get(elem.get('ref') or '')
                    if wanted is not None:
                        elem.set('version', wanted)
                elif elem.tag == 'Synset':
                    sid = elem.get('id') or ''
                    for rel in list(elem.iterchildren('SynsetRelation')):
                        if (sid, rel.get('relType') or '', rel.get('target') or '') in self.drop:
                            elem.remove(rel)
                etree.indent(elem, space='  ', level=2)
                out.write(serialize(elem))
            out.write('</LexicalResource>\n')
        tmp.replace(output)
        return {'changed': True, **self.log}


def _lexicon_versions(path: Path) -> list[tuple[str, str]]:
    """(id, version) of each Lexicon of a file."""
    return [(elem.get('id') or '', elem.get('version') or '')
            for _event, elem in iter_lmf(path, LEXICON_TAGS, events=('start',))]


def fix_lmf(source: Path, output: Path,
            removed: Mapping[str, Mapping[tuple[str, str], str]],
            versions: dict[str, str] | None = None) -> dict:
    """Leave the merge's removed hyponymy relations out of one cleaned
    WN-LMF file (see LmfFixer).

    Args:
        source: The cleaned file (Step 1).
        output: The fixed file.
        removed: {lexicon id: {(hyponym, hypernym): why}} (read_merge_fixes()).
        versions: Lexicon id -> version of the fixed files so far; updated
            with this file's lexicons.

    Returns:
        What was done, with ``changed``.
    """
    fixer = LmfFixer(source, removed, versions)
    done = fixer.write(output)
    if versions is not None:
        versions.update(fixer.versions)
    return done


def _replace_if_changed(tmp: Path, dest: Path) -> bool:
    """Move *tmp* to *dest* unless they are the same (so an unchanged file
    keeps its time, and its archive is not remade).  True if *dest* changed."""
    if dest.exists() and filecmp.cmp(tmp, dest, shallow=False):
        tmp.unlink()
        return False
    shutil.move(tmp, dest)
    return True


def fix_all(presynth: Path, lmf_dir: Path,
            removed: Mapping[str, Mapping[tuple[str, str], str]]) -> tuple[int, int]:
    """Fix every cleaned file sources.json lists into *lmf_dir*, each with
    its cleaning log (plus ``merge_fixes``) beside it.

    The concepts lexicons of the multi-lexicon releases go first, so that
    their members Require the versions they end up with.  A file whose
    fixed form is already there is left alone (keeping its time), and the
    files of lexicons no longer listed are removed.

    Args:
        presynth: The cleaned files' directory (bin/cygnets_presynth).
        lmf_dir: Where the fixed files go (bin/lmf).
        removed: The merge's removals by lexicon id (read_merge_fixes()).

    Returns:
        (files written, files already up to date).
    """
    sources = read_sources(presynth)
    lmf_dir.mkdir(parents=True, exist_ok=True)
    versions: dict[str, str] = {}
    written = kept = 0
    current: set[str] = set()
    for _lexicon, entry in sorted(sources.items(),
                                  key=lambda kv: (kv[1].get('requires') is not None, kv[0])):
        source = presynth / entry['file']
        if not source.exists():
            print(f'  {entry["file"]} missing, not fixed')
            continue
        output = lmf_dir / entry['file']
        current.update({output.name, log_path(output).name})
        tmp = lmf_dir / f'.{output.name}.new'
        done = fix_lmf(source, tmp, removed, versions)
        log_file = log_path(source)
        log = json.loads(log_file.read_text(encoding='utf-8')) if log_file.exists() else {}
        log['merge_fixes'] = done
        tmp_log = lmf_dir / f'.{log_path(output).name}.new'
        tmp_log.write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding='utf-8')
        changed = _replace_if_changed(tmp, output)
        changed = _replace_if_changed(tmp_log, log_path(output)) or changed
        if changed:
            written += 1
        else:
            kept += 1
    for stale in sorted(lmf_dir.iterdir()):
        if stale.is_file() and stale.name not in current:
            stale.unlink()
    return written, kept
