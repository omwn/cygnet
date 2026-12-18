"""The relation registry: the relations Cygnet keeps and how WN-LMF names map
onto them.

The registry is ``relations.toml`` beside this module: Table 5 of the
WN-LMF 2026 paper, in lowercase, split into concept relations and sense
relations.  Every relation is stored once, in the direction its name reads
("X class_hyponym_of Y"), and the inverse is implied.  Parents (Table 5's
indentation: ``hyponym_of`` above ``class_hyponym_of`` and
``instance_hyponym_of``, and so on) are relation types in their own right,
used when a source gives no subtype.

Use :func:`registry` for the loaded registry and :meth:`Registry.map_lmf` to
map a WN-LMF relType (or a legacy alias) onto a Cygnet relation.
:func:`web_relations` is the registry as the web page reads it
(``web/relations.json``, written by the build with
:func:`write_web_relations`).
"""

from __future__ import annotations

import functools
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REGISTRY_FILE = Path(__file__).with_name('relations.toml')
KINDS = ('concept', 'sense')


@dataclass(frozen=True)
class Relation:
    """One relation type of the registry.

    Attributes:
        name: Its name, e.g. 'part_meronym_of'.
        kind: 'concept' or 'sense'.
        parent: The relation it is a subtype of, or None.
        symmetric: X r Y implies Y r X.
        label: English label of X -> Y.
        inverse_label: English label of Y -> X.
        lmf: WN-LMF names meaning X <name> Y.
        lmf_inverse: WN-LMF names meaning Y <name> X.
        source_class: For a relation sources store both ways, the class
            its source should have (see relations.toml).
        target_class: Likewise, the class of its target.
        category: The group of a relation without a parent (taxonomy,
            parts, ...); None on a subtype, which is in its parent's.
        colour: The colour the page draws it in, or None for its parent's.
        labels: ``label`` in other languages, by language code.
        inverse_labels: ``inverse_label`` in other languages.
    """

    name: str
    kind: str
    parent: str | None
    symmetric: bool
    label: str
    inverse_label: str
    lmf: tuple[str, ...] = ()
    lmf_inverse: tuple[str, ...] = ()
    source_class: str | None = None
    target_class: str | None = None
    category: str | None = None
    colour: str | None = None
    labels: tuple[tuple[str, str], ...] = ()
    inverse_labels: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Mapping:
    """What a source relation type becomes.

    Attributes:
        name: The Cygnet relation.
        flip: The source and target are to be swapped.
    """

    name: str
    flip: bool


@dataclass
class Registry:
    """The relations of one registry file, by kind and name."""

    relations: dict[str, dict[str, Relation]]
    dropped: dict[str, frozenset[str]]
    _lmf: dict[str, dict[str, Mapping]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for kind, relations in self.relations.items():
            table: dict[str, Mapping] = {}
            for rel in relations.values():
                for name, flip in [(rel.name, False), *((n, False) for n in rel.lmf),
                                   *((n, True) for n in rel.lmf_inverse)]:
                    if name in table and table[name] != Mapping(rel.name, flip):
                        raise ValueError(f'{kind} relation type {name!r} maps to both '
                                         f'{table[name].name} and {rel.name}')
                    table[name] = Mapping(rel.name, flip)
            self._lmf[kind] = table

    def names(self, kind: str) -> list[str]:
        """The relation names of a kind, in registry order."""
        return list(self.relations[kind])

    def get(self, kind: str, name: str) -> Relation:
        """The relation *name* of *kind*; KeyError if there is none."""
        return self.relations[kind][name]

    def map_lmf(self, kind: str, rel_type: str) -> Mapping | None:
        """The Cygnet relation a source relation type means.

        Args:
            kind: 'concept' (SynsetRelation) or 'sense' (SenseRelation).
            rel_type: The relType, or the dc:type of a relType="other",
                as the source writes it.

        Returns:
            The mapping, or None for a type outside Table 5 (dropped).
        """
        return self._lmf[kind].get(rel_type)

    def lmf_names(self, kind: str) -> frozenset[str]:
        """Every source relation type that maps to a relation of *kind*."""
        return frozenset(self._lmf[kind])

    def ancestors(self, kind: str, name: str) -> list[str]:
        """The parents of a relation, nearest first."""
        out = []
        seen = {name}
        parent = self.relations[kind][name].parent
        while parent is not None:
            if parent in seen:
                raise ValueError(f'{kind} relation hierarchy has a cycle at {parent}')
            seen.add(parent)
            out.append(parent)
            parent = self.relations[kind][parent].parent
        return out

    def top(self, kind: str, name: str) -> str:
        """The relation without a parent that *name* is (a subtype of)."""
        ancestors = self.ancestors(kind, name)
        return ancestors[-1] if ancestors else name

    def subtree(self, kind: str, name: str) -> list[str]:
        """A relation and all its subtypes, in registry order: what a query
        for *name* covers."""
        return [n for n in self.relations[kind]
                if n == name or name in self.ancestors(kind, n)]


def load_registry(path: Path = REGISTRY_FILE) -> Registry:
    """Read a registry file.

    Args:
        path: The TOML file (default: cygnet_build/relations.toml).

    Returns:
        The registry.
    """
    data = tomllib.loads(Path(path).read_text(encoding='utf-8'))
    relations: dict[str, dict[str, Relation]] = {}
    for kind in KINDS:
        relations[kind] = {}
        for name, spec in data.get(kind, {}).items():
            relations[kind][name] = Relation(
                name=name, kind=kind, parent=spec.get('parent'),
                symmetric=bool(spec.get('symmetric', False)),
                label=spec.get('label', name.replace('_', ' ')),
                inverse_label=spec.get('inverse_label', name.replace('_', ' ')),
                lmf=tuple(spec.get('lmf', ())), lmf_inverse=tuple(spec.get('lmf_inverse', ())),
                source_class=spec.get('source_class'), target_class=spec.get('target_class'),
                category=spec.get('category'), colour=spec.get('colour'),
                labels=tuple(sorted(spec.get('labels', {}).items())),
                inverse_labels=tuple(sorted(spec.get('inverse_labels', {}).items())))
    dropped = {kind: frozenset(data.get('dropped', {}).get(kind, ())) for kind in KINDS}
    return Registry(relations, dropped)


@functools.cache
def registry() -> Registry:
    """The registry of cygnet_build/relations.toml, read once."""
    return load_registry()


# web/relations.json's own format: a page refuses a file of another.
WEB_RELATIONS_FORMAT = 1


def derivation_subtype(lemma_a: str, lemma_b: str) -> str:
    """The subtype of a WN-LMF derivation link between senses of two lemmas.

    Zero derivation when the lemmas are the same, ignoring case (fish n /
    fish v; Braille / braille: a capital is spelling, not morphology), else
    morphological derivation (deliver / delivery).

    Args:
        lemma_a: The lemma of one sense's lexeme.
        lemma_b: The lemma of the other's.

    Returns:
        'zero_derivation' or 'morphological_derivation'.
    """
    if lemma_a.casefold() == lemma_b.casefold():
        return 'zero_derivation'
    return 'morphological_derivation'


def web_relations(reg: Registry | None = None) -> dict:
    """The registry as the web page reads it (``web/relations.json``).

    Args:
        reg: The registry; the default one if None.

    Returns:
        ``{"format": 1, "concept": {name: entry}, "sense": {name: entry}}``,
        the relations in registry order (parents first).  An entry has
        ``parent`` (or null), ``top`` (the relation without a parent it
        comes under: the page groups relations by it), ``symmetric``,
        ``label``, ``inverse_label``, ``category`` and ``colour`` (both
        taken from the parent where the relation has none of its own),
        and, where the registry has labels in other languages, ``labels``
        and ``inverse_labels`` by language code.
    """
    reg = reg or registry()
    out: dict = {'format': WEB_RELATIONS_FORMAT}
    for kind in KINDS:
        entries: dict[str, dict] = {}
        for name, rel in reg.relations[kind].items():
            lineage = [rel, *(reg.get(kind, p) for p in reg.ancestors(kind, name))]
            entry = {
                'parent': rel.parent,
                'top': lineage[-1].name,
                'symmetric': rel.symmetric,
                'label': rel.label,
                'inverse_label': rel.inverse_label,
                'category': lineage[-1].category,
                'colour': next((r.colour for r in lineage if r.colour), None),
            }
            if rel.labels:
                entry['labels'] = dict(rel.labels)
            if rel.inverse_labels:
                entry['inverse_labels'] = dict(rel.inverse_labels)
            entries[name] = entry
        out[kind] = entries
    return out


def write_web_relations(path: Path, reg: Registry | None = None) -> None:
    """Write :func:`web_relations` as JSON to *path* (``web/relations.json``)."""
    text = json.dumps(web_relations(reg), ensure_ascii=False, indent=1) + '\n'
    Path(path).write_text(text, encoding='utf-8')
