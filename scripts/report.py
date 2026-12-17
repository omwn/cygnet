#!/usr/bin/env python3
"""Report data-quality issues in a cleaned wordnet (Step 1 output): its
.cyg file, or the cleaned WN-LMF file build.sh --with-lmf writes.

Each issue section explains what Cygnet silently drops or modifies, phrased
for upstream wordnet maintainers who may not know Cygnet's internals.  The
cleaning log is read from bin/cygnets_presynth/ (beside a cleaned WN-LMF
file, or under the .cyg file's name).

Usage:
    uv run python scripts/report.py bin/cyg/LANG.cyg [...]
    uv run python scripts/report.py --all      # scan every .cyg file in bin/cyg
    uv run python scripts/report.py --md wn.cyg  # Markdown output
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from cygnet_build.format import cyg
from cygnet_build.lmf import (
    INVERSE_CONCEPT_RELATIONS,
    INVERSE_SENSE_RELATIONS,
    LEXICON_TAGS,
    iter_lmf,
    parse_note,
    pos_label,
    relation_type,
)
from cygnet_build.merge import root_tag
from cygnet_build.presynth import log_path
from cygnet_build.relations import registry

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PRESYNTH_DIR = PROJECT_ROOT / "bin" / "cygnets_presynth"
CYG_DIR = PROJECT_ROOT / "bin" / "cyg"
CONFLICTS_JSON = PROJECT_ROOT / "bin" / "relation_conflicts.json"

_REGISTRY = registry()
# The hyponymy relations: WN-LMF's names, and the registry's (.cyg files).
HYPERNYM_TYPES = frozenset({"hypernym", "instance_hypernym"}) | frozenset(
    _REGISTRY.subtree("concept", "hyponym_of"))

# The relation types of the GWA standard (WN-LMF), plus the registry's
# names (cygnet_build/relations.toml, as in the .cyg files).  Used only by
# check_non_standard_relations()'s INFO-level note: whether Cygnet *keeps*
# a relation is decided by the registry alone (the cleaner drops the rest
# and counts them, reported as "Relations Cygnet does not keep").
# cygnet_build.lmf.INVERSE_CONCEPT_RELATIONS / INVERSE_SENSE_RELATIONS give
# the WN-LMF names with an inverse; a hand-picked baseline adds the others
# (e.g. 'pertainym').
STANDARD_CONCEPT_RELATIONS = frozenset({
    "other",
    "hypernym", "hyponym",
    "instance_hypernym", "instance_hyponym",
    "mero_member", "holo_member",
    "mero_part", "holo_part",
    "mero_substance", "holo_substance",
    "antonym", "similar", "also", "attribute",
    "causes", "is_caused_by",
    "entails", "is_entailed_by",
    "domain_topic", "has_domain_topic",
    "domain_region", "has_domain_region",
    "domain_usage", "has_domain_usage",
    "state",
}) | frozenset(INVERSE_CONCEPT_RELATIONS) | frozenset(INVERSE_CONCEPT_RELATIONS.values()) \
    | frozenset(_REGISTRY.names("concept"))

STANDARD_SENSE_RELATIONS = frozenset({
    "other",
    "antonym", "derivation", "pertainym", "participle",
    "also", "similar", "state",
    "domain_topic", "has_domain_topic",
    "domain_region", "has_domain_region",
    "domain_usage", "has_domain_usage",
    "exemplifies", "is_exemplified_by",
}) | frozenset(INVERSE_SENSE_RELATIONS) | frozenset(INVERSE_SENSE_RELATIONS.values()) \
    | frozenset(_REGISTRY.names("sense"))

# Relation types where asserting A→B and B→A simultaneously is a contradiction
# (symmetric relations, where forward == inverse, are excluded — both
# directions are consistent for those, not conflicting). Derived the same
# way as the standard-relations sets above, for the same reason: a
# hand-picked list drifts out of sync with what cygnet_build.merge actually treats
# as an asymmetric pair.
DIRECTED_RELATION_TYPES = frozenset({
    "hypernym", "hyponym",
    "instance_hypernym", "instance_hyponym",
    "mero_member", "holo_member",
    "mero_part", "holo_part",
    "mero_substance", "holo_substance",
    "causes", "is_caused_by",
    "entails", "is_entailed_by",
}) | frozenset(
    name
    for forward, inverse in INVERSE_CONCEPT_RELATIONS.items()
    if forward != inverse
    for name in (forward, inverse)
) | frozenset(
    name for name in _REGISTRY.names("concept")
    if not _REGISTRY.get("concept", name).symmetric
)

MAX_EXAMPLES = 10


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class WordnetData:
    """Parsed contents of one pre-synth WN-LMF file."""

    resource_id: str = ""
    label: str = ""
    language: str = ""
    version: str = ""

    # concept_id → POS label
    concepts: dict[str, str] = field(default_factory=dict)
    # synset IDs that have at least one <Definition> in this file
    glossed: set[str] = field(default_factory=set)

    # entry_id → language code
    entries: dict[str, str] = field(default_factory=dict)
    # entry IDs whose <Lemma> has a writtenForm
    entries_with_forms: set[str] = field(default_factory=set)

    # entry_id → first wordform text
    entry_forms: dict[str, str] = field(default_factory=dict)

    # concept_id → [sense_ids] (in declaration order)
    concept_senses: dict[str, list[str]] = field(default_factory=dict)

    # sense_id → (entry_id, synset_id)
    senses: dict[str, tuple[str, str]] = field(default_factory=dict)

    # (plain_text_truncated, frozenset_of_annotated_sense_ids)
    examples: list[tuple[str, frozenset[str]]] = field(default_factory=list)

    # (source_id, relation_type, target_id)
    concept_rels: list[tuple[str, str, str]] = field(default_factory=list)
    sense_rels: list[tuple[str, str, str]] = field(default_factory=list)

    duplicate_concept_ids: list[str] = field(default_factory=list)
    duplicate_entry_ids: list[str] = field(default_factory=list)
    duplicate_sense_ids: list[str] = field(default_factory=list)


@dataclass
class Issue:
    severity: str   # CRITICAL | WARNING | INFO
    title: str
    total: int
    explanation: str
    recommendation: str
    items: list[str]  # up to MAX_EXAMPLES representative instances
    source_hint: str = ""  # where to find the complete list


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def parse_lmf(path: Path) -> WordnetData:
    """Stream-parse a cleaned WN-LMF file into a WordnetData.

    Concepts are the file's synsets (by id); an Example under a Sense counts
    as annotated with that sense when its note carries offsets, a
    synset-level Example as unmatched.
    """
    data = WordnetData()
    language = ""
    for event, elem in iter_lmf(path, (*LEXICON_TAGS, "LexicalEntry", "Synset")):
        if event == "start":
            if elem.tag in LEXICON_TAGS:
                language = elem.get("language", "")
                if not data.resource_id:
                    data.resource_id = elem.get("id", "")
                    data.label = elem.get("label", "") or data.resource_id
                    data.language = language
                    data.version = elem.get("version", "")
            continue
        if elem.getparent() is None or elem.getparent().tag not in LEXICON_TAGS:
            continue
        if elem.tag == "LexicalEntry":
            eid = elem.get("id", "")
            if eid in data.entries:
                data.duplicate_entry_ids.append(eid)
            else:
                data.entries[eid] = language
                lemma = elem.find("Lemma")
                if lemma is not None and lemma.get("writtenForm"):
                    data.entries_with_forms.add(eid)
                    data.entry_forms[eid] = lemma.get("writtenForm")
            for sense in elem.iterchildren("Sense"):
                sid = sense.get("id", "")
                if sid in data.senses:
                    data.duplicate_sense_ids.append(sid)
                else:
                    synset = sense.get("synset", "")
                    data.senses[sid] = (eid, synset)
                    data.concept_senses.setdefault(synset, []).append(sid)
                for rel in sense.iterchildren("SenseRelation"):
                    data.sense_rels.append((sid, relation_type(rel), rel.get("target", "")))
                for example in sense.iterchildren("Example"):
                    text = (example.text or "").strip()[:80]
                    located = "offsets" in parse_note(example.get("note"))
                    data.examples.append((text, frozenset({sid}) if located else frozenset()))
        elif elem.tag == "Synset":
            sid = elem.get("id", "")
            if sid in data.concepts:
                data.duplicate_concept_ids.append(sid)
            else:
                data.concepts[sid] = pos_label(elem.get("partOfSpeech"))
            if elem.find("Definition") is not None:
                data.glossed.add(sid)
            for rel in elem.iterchildren("SynsetRelation"):
                data.concept_rels.append((sid, relation_type(rel), rel.get("target", "")))
            for example in elem.iterchildren("Example"):
                data.examples.append(((example.text or "").strip()[:80], frozenset()))
    return data


def parse_cyg(path: Path) -> WordnetData:
    """Read a .cyg file (cygnet_build.format.cyg) into a WordnetData.

    Lexemes stand where a WN-LMF file has entries; an example counts as
    annotated with the senses of its tokens (a valid file has no example
    without one).  Relations carry the registry's names.
    """
    data = WordnetData()
    header = cyg.read_header(path)
    data.resource_id = header.id
    data.label = header.label or header.id
    data.language = header.language
    data.version = header.version
    for record in cyg.iter_records(path):
        if isinstance(record, cyg.Concept):
            if record.id in data.concepts:
                data.duplicate_concept_ids.append(record.id)
            else:
                data.concepts[record.id] = record.cls
        elif isinstance(record, cyg.Gloss):
            data.glossed.add(record.definiendum)
        elif isinstance(record, cyg.Lexeme):
            if record.id in data.entries:
                data.duplicate_entry_ids.append(record.id)
                continue
            data.entries[record.id] = record.language
            if record.wordforms and record.wordforms[0].form:
                data.entries_with_forms.add(record.id)
                data.entry_forms[record.id] = record.wordforms[0].form
        elif isinstance(record, cyg.Sense):
            if record.id in data.senses:
                data.duplicate_sense_ids.append(record.id)
            else:
                data.senses[record.id] = (record.signifier, record.signified)
                data.concept_senses.setdefault(record.signified, []).append(record.id)
        elif isinstance(record, cyg.Example):
            senses = frozenset(sense for _start, _end, sense in record.annotations)
            data.examples.append((record.text.strip()[:80], senses))
        elif isinstance(record, cyg.Relation):
            rels = data.concept_rels if record.kind == "concept" else data.sense_rels
            rels.append((record.source, record.relation_type, record.target))
    return data


def parse_xml(path: Path) -> WordnetData:
    """A cleaned wordnet, .cyg or WN-LMF, as a WordnetData."""
    if root_tag(path) == "CygnetResource":
        return parse_cyg(path)
    return parse_lmf(path)


# ---------------------------------------------------------------------------
# Label helper
# ---------------------------------------------------------------------------

def label_concept(concept_id: str, data: WordnetData) -> str:
    """Return 'concept_id [local/en]' (or just 'concept_id' if no senses found).

    The local word is the first wordform in the wordnet's own language; the
    English word is the first wordform from an English sense.  If the wordnet
    language is already English, only one word is shown.

    Args:
        concept_id: The concept identifier to label (e.g. 'cili.i1234').
        data: Parsed wordnet data containing sense and entry information.

    Returns:
        Human-readable label string, e.g. 'cili.i1234 [anjing/dog]'.
    """
    wn_lang = data.language
    local_form: str | None = None
    en_form: str | None = None

    for sid in data.concept_senses.get(concept_id, []):
        eid, _ = data.senses[sid]
        form = data.entry_forms.get(eid, "")
        if not form:
            continue
        lang = data.entries.get(eid, "")
        if local_form is None and lang == wn_lang:
            local_form = form
        if en_form is None and lang == "en":
            en_form = form
        if local_form is not None and en_form is not None:
            break

    if local_form and en_form and wn_lang != "en":
        label = f"{local_form}/{en_form}"
    elif local_form:
        label = local_form
    elif en_form:
        label = en_form
    else:
        return concept_id
    return f"{concept_id} [{label}]"


# ---------------------------------------------------------------------------
# Cycle detection (Kahn's topological sort + DFS path reconstruction)
# ---------------------------------------------------------------------------

def _find_hypernym_cycles(data: WordnetData) -> list[list[str]]:
    """Return one representative cycle path per cyclic SCC in the hypernym graph."""
    hypernyms: dict[str, list[str]] = defaultdict(list)
    all_nodes: set[str] = set()
    for src, rel, tgt in data.concept_rels:
        if rel in HYPERNYM_TYPES:
            hypernyms[src].append(tgt)
            all_nodes.update((src, tgt))

    if not all_nodes:
        return []

    # Kahn's: propagate in-degree removals to find un-processable (cyclic) nodes
    in_degree: dict[str, int] = defaultdict(int)
    for targets in hypernyms.values():
        for tgt in targets:
            in_degree[tgt] += 1

    queue = [n for n in all_nodes if in_degree[n] == 0]
    acyclic: set[str] = set()
    while queue:
        node = queue.pop()
        acyclic.add(node)
        for tgt in hypernyms.get(node, []):
            in_degree[tgt] -= 1
            if in_degree[tgt] == 0:
                queue.append(tgt)

    cyclic = all_nodes - acyclic
    if not cyclic:
        return []

    # Reconstruct one path per connected component of cyclic nodes
    cycles: list[list[str]] = []
    visited: set[str] = set()
    for start in sorted(cyclic):
        if start in visited:
            continue
        path: list[str] = []
        in_path: dict[str, int] = {}
        node = start
        while node not in in_path and node in cyclic:
            in_path[node] = len(path)
            path.append(node)
            nxt = next((t for t in hypernyms.get(node, []) if t in cyclic), None)
            if nxt is None:
                break
            node = nxt
        if node in in_path:
            cycle = path[in_path[node]:] + [node]
            cycles.append(cycle)
            visited.update(cycle[:-1])

    return cycles


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------

def check_empty_entries(data: WordnetData) -> Issue | None:
    empty = sorted(data.entries.keys() - data.entries_with_forms)
    if not empty:
        return None

    # Count senses that would also be lost
    entry_set = set(empty)
    lost_senses = sum(
        1 for _sid, (eid, _cid) in data.senses.items() if eid in entry_set
    )

    return Issue(
        severity="CRITICAL",
        title="Word entries with no wordforms",
        total=len(empty),
        explanation=(
            f"Cygnet drops any <LexicalEntry> whose <Lemma> has no writtenForm, "
            f"silently discarding {lost_senses} sense(s) under them."
        ),
        recommendation=(
            "Give each <LexicalEntry> a <Lemma writtenForm=\"...\"/>. "
            "If the entry is intentionally empty, remove it and its <Sense> elements."
        ),
        items=empty[:MAX_EXAMPLES],
    )


def check_unglossed_concepts(data: WordnetData) -> Issue | None:
    """Synsets declared in this file that have no <Definition> in this file."""
    missing = sorted(cid for cid in data.concepts if cid not in data.glossed)
    if not missing:
        return None

    concept_sense_count: dict[str, int] = defaultdict(int)
    for _sid, (_eid, cid) in data.senses.items():
        if cid in data.concepts and cid not in data.glossed:
            concept_sense_count[cid] += 1
    affected_senses = sum(concept_sense_count.values())

    items = [
        f"{label_concept(cid, data)} ({data.concepts[cid]}, {concept_sense_count.get(cid, 0)} sense(s) lost)"
        for cid in missing[:MAX_EXAMPLES]
    ]
    return Issue(
        severity="CRITICAL",
        title="Concepts without definitions",
        total=len(missing),
        explanation=(
            "Cygnet requires every concept (synset) to have a definition. "
            f"These {len(missing)} synset(s) have no <Definition> in this file and will be "
            f"removed, taking {affected_senses} sense(s) with them."
        ),
        recommendation=(
            "Add a <Definition> to each <Synset>, or remove the synset and its "
            "senses if it is genuinely unused."
        ),
        items=items,
    )


def check_hypernym_cycles(data: WordnetData) -> Issue | None:
    cycles = _find_hypernym_cycles(data)
    if not cycles:
        return None

    all_cyclic: set[str] = set()
    for cycle in cycles:
        all_cyclic.update(cycle[:-1])

    items = [
        " → ".join(label_concept(node, data) for node in cycle)
        for cycle in cycles[:MAX_EXAMPLES]
    ]

    return Issue(
        severity="CRITICAL",
        title="Hypernym loops (cycles in the is-a hierarchy)",
        total=len(cycles),
        explanation=(
            f"A concept cannot be its own ancestor. "
            f"Cygnet finds {len(all_cyclic)} concept(s) involved in {len(cycles)} "
            f"hypernym cycle(s) and removes the relation that closes each loop. "
            "This causes silent data loss."
        ),
        recommendation=(
            "Check the hypernym direction for the concepts below. "
            "The correct direction is more-specific → more-general "
            "(e.g., 'dog hypernym animal', not 'animal hypernym dog'). "
            "Each line shows one complete cycle (last node = first node)."
        ),
        items=items,
    )


def check_self_loops(data: WordnetData) -> Issue | None:
    loops = sorted(
        {src for src, _rel, tgt in data.concept_rels if src == tgt}
        | {src for src, _rel, tgt in data.sense_rels if src == tgt}
    )
    if not loops:
        return None
    items = [
        label_concept(x, data) if x in data.concepts else x
        for x in loops[:MAX_EXAMPLES]
    ]
    return Issue(
        severity="WARNING",
        title="Self-referential relations",
        total=len(loops),
        explanation=(
            "These concepts or senses have a relation pointing to themselves. "
            "Self-loops are meaningless and will be silently skipped by Cygnet."
        ),
        recommendation="Remove any <SynsetRelation> or <SenseRelation> whose target is the element it sits in.",
        items=items,
    )


def check_internal_reversed_relations(data: WordnetData) -> Issue | None:
    """Detect cases where this file asserts both A→B and B→A for a directed relation."""
    seen: set[tuple[str, str, str]] = set()
    conflicts: list[str] = []
    already_reported: set[tuple[str, frozenset[str]]] = set()

    for src, rel, tgt in data.concept_rels:
        if rel not in DIRECTED_RELATION_TYPES:
            continue
        key = (rel, frozenset({src, tgt}))
        if (tgt, rel, src) in seen and key not in already_reported:
            src_lbl, tgt_lbl = label_concept(src, data), label_concept(tgt, data)
            conflicts.append(f"{src_lbl} {rel} {tgt_lbl}  ←→  {tgt_lbl} {rel} {src_lbl}")
            already_reported.add(key)
        seen.add((src, rel, tgt))

    if not conflicts:
        return None

    return Issue(
        severity="WARNING",
        title="Contradictory relation directions within this file",
        total=len(conflicts),
        explanation=(
            "This file asserts a directed relation and its reverse between the same pair "
            "of concepts — e.g., both 'A hypernym B' and 'B hypernym A'. "
            "Cygnet accepts the first and skips the second with a warning."
        ),
        recommendation=(
            "Pick one direction per pair. "
            "For hypernym/hyponym: more-specific → more-general (dog hypernym animal). "
            "Only assert one direction; Cygnet auto-generates the inverse."
        ),
        items=conflicts[:MAX_EXAMPLES],
    )


def check_unmatched_examples(data: WordnetData) -> Issue | None:
    """Example sentences whose sense annotations don't reference any sense in this file."""
    known_senses = set(data.senses.keys())
    unmatched: list[str] = []
    for text, sense_ids in data.examples:
        if not sense_ids:
            unmatched.append(f'(no annotations) "{text}"')
        elif not (sense_ids & known_senses):
            unknown = ", ".join(sorted(sense_ids)[:3])
            unmatched.append(f'(unknown senses: {unknown}) "{text}"')
    if not unmatched:
        return None
    return Issue(
        severity="WARNING",
        title="Example sentences with no matching sense annotations",
        total=len(unmatched),
        explanation=(
            "Cygnet stores an example under the sense it illustrates.  The cleaner "
            "moves a synset-level <Example> under the <Sense> whose word it contains "
            "(the word's position goes in note=\"offsets=start,end\"); these examples "
            "are still under a <Synset> because no sense's word was found in them, "
            "and the cleaner discards them: Cygnet has no examples of concepts."
        ),
        recommendation=(
            "Put each <Example> under the <Sense> it illustrates, as WN-LMF 1.4 "
            "allows.  If the example cannot be linked to a specific sense, remove it."
        ),
        items=unmatched[:MAX_EXAMPLES],
    )


def check_non_standard_relations(data: WordnetData) -> Issue | None:
    unknown = sorted(
        {f"concept relation '{r}'" for _, r, _ in data.concept_rels
         if r not in STANDARD_CONCEPT_RELATIONS}
        | {f"sense relation '{r}'" for _, r, _ in data.sense_rels
           if r not in STANDARD_SENSE_RELATIONS}
    )
    if not unknown:
        return None
    return Issue(
        severity="INFO",
        title="Non-standard relation types",
        total=len(unknown),
        explanation=(
            "These relation types are not in the standard Global WordNet Association (GWA) set, "
            "so other tools may not understand them.  Cygnet keeps only the relations "
            "of its registry (Table 5 of the WN-LMF 2026 paper) and drops the rest."
        ),
        recommendation=(
            "Where possible, map to standard GWA relation types "
            "(hypernym, mero_member, antonym, …). "
            "See https://globalwordnet.github.io/schemas/ for the full list."
        ),
        items=unknown[:MAX_EXAMPLES],
    )


def check_duplicate_ids(data: WordnetData) -> list[Issue]:
    issues: list[Issue] = []
    for kind, ids in [
        ("concept", data.duplicate_concept_ids),
        ("entry",   data.duplicate_entry_ids),
        ("sense",   data.duplicate_sense_ids),
    ]:
        if not ids:
            continue
        unique_ids = sorted(set(ids))
        issues.append(Issue(
            severity="CRITICAL",
            title=f"Duplicate {kind} IDs",
            total=len(unique_ids),
            explanation=(
                f"The same {kind} ID appears more than once. "
                "Duplicate concept IDs cause a build crash; "
                "duplicate entry and sense IDs are silently merged or skipped."
            ),
            recommendation=f"Ensure every <{kind.capitalize()}> element has a unique id= attribute.",
            items=unique_ids[:MAX_EXAMPLES],
        ))
    return issues


def check_glossed_concepts_without_senses(data: WordnetData) -> Issue | None:
    """Concepts in this file that have a gloss but no senses pointing to them."""
    has_sense: set[str] = {cid for _sid, (_eid, cid) in data.senses.items()}
    orphan = sorted(
        cid for cid in data.concepts
        if cid in data.glossed and cid not in has_sense
    )
    if not orphan:
        return None
    return Issue(
        severity="INFO",
        title="Defined concepts with no senses in this file",
        total=len(orphan),
        explanation=(
            "These concepts have a definition but no word sense in this file links to them. "
            "If no other loaded wordnet supplies a sense either, they will exist as "
            "definition-only synsets (concepts with no associated words)."
        ),
        recommendation=(
            "If another wordnet is expected to provide senses for these concepts, "
            "this is likely fine. Otherwise, add <Sense> elements or remove the concepts."
        ),
        items=[label_concept(cid, data) for cid in orphan[:MAX_EXAMPLES]],
    )


# ---------------------------------------------------------------------------
# Log-file loading and parsing
# ---------------------------------------------------------------------------

def load_json_log(xml_path: Path) -> dict:
    """Load the per-file cleaner log (``{stem}_log.json``): beside
    *xml_path*, or, for a .cyg file, in bin/cygnets_presynth."""
    path = log_path(xml_path)
    if not path.exists() and cyg.is_cyg(xml_path):
        path = log_path(PRESYNTH_DIR / Path(xml_path).name)
    if not path.exists():
        return {}
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def parse_conflicts_json(
    resource_id: str, xml_stem: str
) -> tuple[list[dict], list[dict]]:
    """Load conflict records for this resource from the structured JSON conflict log.

    Args:
        resource_id: The wordnet's resource ID (e.g. ``'dn'``).
        xml_stem: The pre-synth filename stem (e.g. ``'dn-2025-07-03'``).

    Returns:
        ``(reversed_rels, cycles)`` — record dicts for this resource.
        Reversed relations are matched on resource ID; cycles on the
        pre-synth filename stem, which is what check_and_remove_new_cycles()
        logs them under.
    """
    if not CONFLICTS_JSON.exists():
        return [], []

    with open(CONFLICTS_JSON, encoding='utf-8') as fh:
        data = json.load(fh)

    reversed_rels = [
        r for r in data.get('reversed_relations', [])
        if r.get('resource_id') == resource_id
    ]
    cycles = [
        c for c in data.get('cycles', [])
        if c.get('xml_stem') == xml_stem
    ]
    return reversed_rels, cycles


# ---------------------------------------------------------------------------
# Checks derived from log files
# ---------------------------------------------------------------------------

def _diversify(entries: list[dict], limit: int) -> list[dict]:
    """Pick up to *limit* entries, spread across distinct candidate-wordform
    groups (a proxy for "distinct concept") round-robin, rather than taking
    the first *limit* in file order.

    failed_matches records don't carry a concept/synset id, but entries for
    the same concept share the same candidate_wordforms list, so grouping on
    that is the closest available proxy. Without this, a concept whose
    examples happen to appear first in the source file (e.g. a common word
    with many corpus examples that all fail morphological matching) fills
    the whole sample and looks like a single dominant bug rather than one
    concept among many.
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for entry in entries:
        groups[tuple(entry.get("candidate_wordforms", []))].append(entry)

    picked: list[dict] = []
    group_iters = [iter(g) for g in groups.values()]
    while len(picked) < limit and group_iters:
        for it in list(group_iters):
            try:
                picked.append(next(it))
            except StopIteration:
                group_iters.remove(it)
                continue
            if len(picked) >= limit:
                break
    return picked


def issues_from_json_log(log: dict, log_path: Path | None = None) -> list[Issue]:
    """Turn cleaner-log entries into Issue objects."""
    if not log:
        return []

    issues: list[Issue] = []

    def _add(issue: Issue | None) -> None:
        if issue is not None:
            issues.append(issue)

    # POS mismatches between the synset's declared POS and the CILI concept's POS
    sc_mm = log.get("synset_concept_pos_mismatches", {})
    if sc_mm.get("total_count", 0):
        by_pair = sc_mm.get("by_pos_pair", {})
        items = [f"{pair}: {count} case(s)" for pair, count in sorted(by_pair.items())]
        _add(Issue(
            severity="WARNING",
            title="POS mismatches: synset vs CILI concept",
            total=sc_mm["total_count"],
            explanation=(
                "These synsets declare a part-of-speech that differs from what the "
                "Collaborative Interlingual Index (CILI) records for the same concept. "
                "Cygnet stores the CILI POS; the wordnet's POS is ignored."
            ),
            recommendation=(
                "Check whether the POS tags in your source data are correct. "
                "If the CILI record is wrong, consider filing a bug at "
                "https://github.com/globalwordnet/cili."
            ),
            items=items[:MAX_EXAMPLES],
            source_hint=(
                f"{log_path.name} (synset_concept_pos_mismatches.by_pos_pair)"
                if log_path else ""
            ),
        ))

    # POS mismatches between a lexeme's POS and its linked concept's POS
    lc_mm = log.get("lexeme_concept_pos_mismatches", {})
    if lc_mm.get("total_count", 0):
        by_pair = lc_mm.get("by_pos_pair", {})
        items = [f"{pair}: {count} case(s)" for pair, count in sorted(by_pair.items())]
        _add(Issue(
            severity="WARNING",
            title="POS mismatches: lexeme vs its concept",
            total=lc_mm["total_count"],
            explanation=(
                "These word entries are tagged with a part-of-speech that differs "
                "from the concept they sense. For example, a verb entry linked to a "
                "noun concept. Cygnet keeps one class, on the concept; a lexeme has "
                "none, so the sense stays with its lexeme.  The mismatch may indicate "
                "an incorrect sense link."
            ),
            recommendation=(
                "Review entries whose POS does not match their concept. "
                "Either correct the POS tag on the lexeme or re-link it to the right concept."
            ),
            items=items[:MAX_EXAMPLES],
            source_hint=(
                f"{log_path.name} (lexeme_concept_pos_mismatches.by_pos_pair)"
                if log_path else ""
            ),
        ))

    # POS codes with no mapping to a standard WN-LMF category. The concept's
    # class is taken from elsewhere, and a cleaned WN-LMF file writes it as
    # the inferred partOfSpeech. One Issue per distinct code (not lumped together) so the
    # cross-wordnet --summary groups matching codes (e.g. two wordnets both
    # using an empty string) under the same title.
    invalid_pos = log.get("invalid_pos_values", {})
    for code, count in sorted(invalid_pos.items(), key=lambda kv: -kv[1]):
        label = repr(code) if code else "(empty)"
        _add(Issue(
            severity="CRITICAL",
            title=f"Unrecognised part-of-speech code {label}",
            total=count,
            explanation=(
                f"{count:,} concept(s) used the part-of-speech code {label}, which "
                "Cygnet does not recognise (valid codes: n, v, a, r, s, c, p, x, u). "
                "Cygnet takes the class of such a concept from CILI, its lemmas or its "
                "hyponymy neighbours, and leaves the concept out, with its senses, if "
                "none gives one."
            ),
            recommendation=(
                f"Check your source data for the {label} code and either map it to a "
                "standard WN-LMF part-of-speech before conversion, or report it "
                "upstream if it indicates a missing or incorrect partOfSpeech attribute."
            ),
            items=[],
            source_hint=f"{log_path.name} (invalid_pos_values)" if log_path else "",
        ))

    # Concepts left out because no class could be decided for them, and the
    # relations outside the registry (both from the .cyg writer's log)
    cyg_log = log.get("cyg", {})
    without = cyg_log.get("without_class", {})
    if without.get("concepts", 0):
        _add(Issue(
            severity="CRITICAL",
            title="Concepts with no class",
            total=without["concepts"],
            explanation=(
                f"{without['concepts']:,} concept(s) have no usable class: none from CILI, "
                "their part of speech, their lemmas or their hyponymy neighbours.  Cygnet "
                f"leaves them out, with {without.get('senses', 0):,} sense(s)."
            ),
            recommendation=(
                "Give these synsets (or their entries) a valid partOfSpeech, or link "
                "them to CILI."
            ),
            items=[],
            source_hint=f"{log_path.name} (cyg.without_class)" if log_path else "",
        ))
    dropped = cyg_log.get("relations_dropped", {})
    dropped_items = [
        f"{kind} relation '{rel}': {count:,}"
        for kind in ("concept", "sense")
        for rel, count in sorted(dropped.get(kind, {}).items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    if dropped_items:
        _add(Issue(
            severity="INFO",
            title="Relations Cygnet does not keep",
            total=sum(sum(d.values()) for d in dropped.values()),
            explanation=(
                "Cygnet keeps only the relations of its registry (Table 5 of the "
                "WN-LMF 2026 paper: hyponymy, meronymy, opposition, antonymy, causes, "
                "entails, ...).  These relations of the file are not in it and were "
                "dropped."
            ),
            recommendation=(
                "No action required: the relations stay in your wordnet, and other "
                "tools can use them."
            ),
            items=dropped_items[:MAX_EXAMPLES],
            source_hint=f"{log_path.name} (cyg.relations_dropped)" if log_path else "",
        ))

    # Relations dropped because the same relation was already established by another wordnet
    rp = log.get("relation_processing", {})
    skipped = rp.get("skipped_existing_relations", {}).get("concept_relations", {}).get("count", 0)
    if skipped:
        _add(Issue(
            severity="INFO",
            title="Concept relations already covered by another wordnet",
            total=skipped,
            explanation=(
                f"{skipped:,} concept relation(s) from this file were skipped because an "
                "identical relation was already loaded from a different wordnet (e.g. OEWN). "
                "This is usually harmless — Cygnet stores the relation once."
            ),
            recommendation=(
                "No action required unless you believe your relation direction differs "
                "from the one already in Cygnet. In that case, see the reversed-relation "
                "section of this report."
            ),
            items=[],
        ))

    # Category mismatches in relations (source/target have incompatible POS for the relation type)
    cat_mm = rp.get("ontological_category_mismatches", {}).get("count", 0)
    if cat_mm:
        _add(Issue(
            severity="WARNING",
            title="Relations with incompatible POS categories",
            total=cat_mm,
            explanation=(
                f"{cat_mm:,} relation(s) were skipped because the source and target concepts "
                "have part-of-speech categories that are incompatible with the relation type "
                "(e.g., a hypernym between a NOUN and a VERB)."
            ),
            recommendation=(
                "Review relations whose source and target are from different POS categories. "
                "Hypernym/hyponym chains should connect concepts of the same POS."
            ),
            items=[],
        ))

    # Synsets with no CILI mapping (stored under a wordnet-local ID)
    missing_cili = log.get("missing_cili_concepts", {}).get("count", 0)
    if missing_cili:
        _add(Issue(
            severity="INFO",
            title="Synsets without a CILI mapping",
            total=missing_cili,
            explanation=(
                f"{missing_cili:,} synset(s) in this wordnet have no entry in the "
                "Collaborative Interlingual Index (CILI) and are stored under a "
                "wordnet-local identifier. They will not be linked to concepts from "
                "other wordnets."
            ),
            recommendation=(
                "To interlink these synsets, submit them to CILI: "
                "https://github.com/globalwordnet/cili"
            ),
            items=[],
        ))

    # ili values that are not ILIs ("i" and digits), '' or "in"
    junk = log.get("junk_ili", {})
    if junk.get("count"):
        _add(Issue(
            severity="WARNING",
            title="ili values that are not ILIs",
            total=junk["count"],
            explanation=(
                f"{junk['count']:,} synset(s) have an ili attribute that is not an ILI "
                "(an i followed by digits), nor \"\" or \"in\".  Cygnet treats them as "
                "synsets without an ILI."
            ),
            recommendation=(
                'Write ili="" for a synset that has no ILI, ili="in" to propose a '
                "new one, and the ILI itself, with no spaces, otherwise."
            ),
            items=[f"{sid}: ili={value!r}"
                   for sid, value in list(junk.get("synsets", {}).items())[:MAX_EXAMPLES]],
            source_hint=f"{log_path.name} (junk_ili)" if log_path else "",
        ))

    # ILIs given to more than one synset; dropped from all of them
    repeated = log.get("repeated_ili", {}).get("synsets", {})
    if repeated:
        _add(Issue(
            severity="WARNING",
            title="ILIs shared by more than one synset",
            total=len(repeated),
            explanation=(
                f"{len(repeated):,} ILI(s) are each assigned to more than one synset. "
                "An ILI identifies a single concept, and it is not clear which synset "
                "is right, so none of them is linked to it: each is stored under a "
                "wordnet-local identifier instead."
            ),
            recommendation=(
                "Keep each ILI on exactly one synset: merge synsets that are true "
                "duplicates, and remove or correct the ILI on the others."
            ),
            items=[f"{ili}: {', '.join(ids)}"
                   for ili, ids in list(repeated.items())[:MAX_EXAMPLES]],
            source_hint=f"{log_path.name} (repeated_ili)" if log_path else "",
        ))

    # Senses whose synset could not be resolved during conversion
    sense_miss = log.get("sense_missing_synset", {}).get("count", 0)
    if sense_miss:
        _add(Issue(
            severity="WARNING",
            title="Senses with unresolvable synset (cleaning time)",
            total=sense_miss,
            explanation=(
                f"{sense_miss:,} sense(s) were dropped during conversion because "
                "their synset ID could not be resolved. These senses are absent from "
                "the pre-synthesised file entirely."
            ),
            recommendation=(
                "Check your source LMF file for sense elements whose synset= attribute "
                "does not match any declared synset ID."
            ),
            items=[],
        ))

    # Example sentences that couldn't be matched to a sense during cleaning
    ex_stats = log.get("statistics", {}).get("examples", {})
    ex_skipped = ex_stats.get("skipped", 0)
    if ex_skipped:
        failed = ex_stats.get("failed_matches", [])
        items = []
        for entry in _diversify(failed, MAX_EXAMPLES):
            text = entry.get("text", "")[:70]
            forms = entry.get("candidate_wordforms", [])
            if forms:
                forms_str = ", ".join(f'"{f}"' for f in forms[:3])
                items.append(f'"{text}" (looked for: {forms_str})')
            else:
                items.append(f'"{text}" (no senses/wordforms found for this concept)')
        _add(Issue(
            severity="WARNING",
            title="Example sentences not matched to a sense (cleaning time)",
            total=ex_skipped,
            explanation=(
                f"{ex_skipped:,} example sentence(s) could not be linked to a sense during cleaning. "
                "Two failure modes are possible: (1) the concept had no senses so no "
                "candidate wordforms could be identified — marked 'no senses/wordforms "
                "found'; (2) the target word could not be matched in the sentence text "
                "after morphological analysis. For mode (2), some mismatches are due to "
                "limitations in our morphological analyser rather than errors in your "
                "data — we apologise for the false positives. "
                "These examples are discarded: in Cygnet an example belongs to the senses "
                "it illustrates, and to nothing else."
            ),
            recommendation=(
                "For items marked 'no senses/wordforms found': check whether the concept "
                "has <Sense> elements in this file — if not, add them or remove the example. "
                "For morphological mismatches: if the word (or an inflected form) genuinely "
                "appears in the sentence, no action is needed on your side."
            ),
            items=items,
            source_hint=(
                f"{log_path.name} (statistics.examples.failed_matches)"
                if log_path else ""
            ),
        ))

    return issues



def issues_from_conflicts_log(
    reversed_rels: list[dict],
    cycles: list[dict],
    data: WordnetData,
    xml_stem: str = "",
) -> list[Issue]:
    """Build Issue objects from structured conflict records."""
    issues: list[Issue] = []

    if reversed_rels:
        other_resources: set[str] = set()
        items: list[str] = []
        for rec in reversed_rels[:MAX_EXAMPLES]:
            src, rel, tgt = rec['src'], rec['rel'], rec['tgt']
            other = rec.get('prior_resource', '?')
            items.append(
                f"{label_concept(src, data)} {rel} {label_concept(tgt, data)}"
                f"  (contradicts [{other}])"
            )
            other_resources.add(other)
        others_str = ", ".join(sorted(other_resources)) or "another wordnet"
        issues.append(Issue(
            severity="CRITICAL",
            title="Relations reversed relative to another wordnet",
            total=len(reversed_rels),
            explanation=(
                f"Cygnet skipped {len(reversed_rels):,} relation(s) from this wordnet "
                f"because they contradict relations already established by {others_str}. "
                "For example, if OEWN asserts 'dog hypernym animal', this wordnet must "
                "not assert 'animal hypernym dog' — that reverses an established fact."
            ),
            recommendation=(
                "Check the direction of the relations listed below. "
                "The standard convention is more-specific → more-general "
                "(hypernym points UP the hierarchy, not down). "
                "If you believe the other wordnet is wrong, contact its maintainers."
            ),
            items=items,
            source_hint=f"{CONFLICTS_JSON.name} (reversed_relations, resource_id={data.resource_id})",
        ))

    if cycles:
        items = []
        for rec in cycles[:MAX_EXAMPLES]:
            src, rel, tgt = rec['src'], rec['rel'], rec['tgt']
            chain_ids = rec.get('chain', [])
            labelled_chain = " → ".join(label_concept(n, data) for n in chain_ids)
            items.append(
                f"{label_concept(src, data)} {rel} {label_concept(tgt, data)}"
                f"  (chain: {labelled_chain})"
            )
        issues.append(Issue(
            severity="CRITICAL",
            title="Hypernym cycles spanning multiple wordnets",
            total=len(cycles),
            explanation=(
                f"Cygnet removed {len(cycles):,} hypernym relation(s) from this "
                "wordnet because, together with relations from other wordnets already "
                "in the database at the time this file was merged, they formed a cycle "
                "in the IS-A hierarchy. The 'existing chain' shows the path that was "
                "already present."
            ),
            recommendation=(
                "For each entry below, the relation on the left was removed. "
                "Check whether the hypernym direction is correct. "
                "If the other wordnet's chain is wrong, report it there."
            ),
            items=items,
            source_hint=f"{CONFLICTS_JSON.name} (cycles, xml_stem={xml_stem or data.resource_id})",
        ))

    return issues


def transitive_issue(resource_id: str, data: WordnetData) -> Issue | None:
    """The hypernym relations of this wordnet that its own longer hypernym
    paths imply (``transitive`` records with ``within_resource`` in the
    conflict log).  Those redundant only with another wordnet's relations
    are not this wordnet's to fix, and are not listed."""
    if not CONFLICTS_JSON.exists():
        return None
    with open(CONFLICTS_JSON, encoding='utf-8') as fh:
        records = [r for r in json.load(fh).get('transitive', [])
                   if r.get('resource_id') == resource_id and r.get('within_resource')]
    if not records:
        return None
    items = [f"{label_concept(r['src'], data)} {r['rel']} {label_concept(r['tgt'], data)}"
             f"  (also via: {' → '.join(label_concept(n, data) for n in r.get('chain', []))})"
             for r in records[:MAX_EXAMPLES]]
    return Issue(
        severity="INFO",
        title="Redundant hypernym relations",
        total=len(records),
        explanation=(
            f"{len(records):,} hypernym relation(s) of this wordnet join two concepts "
            "that a longer hypernym path of its own also joins (A under B under C, "
            "and A directly under C).  Cygnet removes such shortcuts (a transitive "
            "reduction of the hierarchy), from the merged database and from this "
            "wordnet's cleaned WN-LMF file."
        ),
        recommendation=(
            "Check whether the direct relation is meant: if the longer path is "
            "right, the direct relation adds nothing and can go."
        ),
        items=items,
        source_hint=f"{CONFLICTS_JSON.name} (transitive, resource_id={resource_id})",
    )


# ---------------------------------------------------------------------------
# Runner and formatter
# ---------------------------------------------------------------------------

def run_checks(data: WordnetData) -> list[Issue]:
    issues: list[Issue] = []

    def _add(issue: Issue | None) -> None:
        if issue is not None:
            issues.append(issue)

    _add(check_empty_entries(data))
    _add(check_unglossed_concepts(data))
    _add(check_hypernym_cycles(data))
    _add(check_self_loops(data))
    _add(check_internal_reversed_relations(data))
    _add(check_unmatched_examples(data))
    _add(check_non_standard_relations(data))
    issues.extend(check_duplicate_ids(data))
    _add(check_glossed_concepts_without_senses(data))

    return issues


def _fmt(n: int) -> str:
    return f"{n:,}"


def format_report(
    path: Path, data: WordnetData, issues: list[Issue], markdown: bool
) -> str:
    lines: list[str] = []
    title = f"{data.label} ({data.resource_id}) v{data.version} — language: {data.language}"
    stats = (
        f"Entries: {_fmt(len(data.entries))}  |  "
        f"Senses: {_fmt(len(data.senses))}  |  "
        f"Concepts: {_fmt(len(data.concepts))}  |  "
        f"Relations: {_fmt(len(data.concept_rels))}"
    )

    if markdown:
        lines += [f"# {title}", f"\n**File:** `{path}`\n", stats + "\n"]
    else:
        w = 70
        lines += ["═" * w, title, "═" * w, f"File: {path}", stats]

    if not issues:
        lines.append("\n✓  No issues found." if not markdown else "\n✓ No issues found.")
        return "\n".join(lines)

    for sev in ("CRITICAL", "WARNING", "INFO"):
        group = [i for i in issues if i.severity == sev]
        if not group:
            continue

        if markdown:
            lines.append(f"\n## {sev}")
        else:
            lines += [f"\n{'─' * 70}", f"  {sev}", f"{'─' * 70}"]

        for issue in group:
            remaining = issue.total - len(issue.items)
            if markdown:
                lines.append(f"\n### {issue.title} ({_fmt(issue.total)})")
                lines.append(f"\n{issue.explanation}")
                lines.append(f"\n**Recommendation:** {issue.recommendation}")
                if issue.items:
                    lines.append("\n**Examples:**")
                    for item in issue.items:
                        lines.append(f"- `{item}`")
                    if remaining > 0:
                        hint = f" — see `{issue.source_hint}`" if issue.source_hint else ""
                        lines.append(f"- _(and {_fmt(remaining)} more{hint})_")
            else:
                lines.append(f"\n  [{_fmt(issue.total)}]  {issue.title}")
                lines.append(f"  {issue.explanation}")
                lines.append(f"  → {issue.recommendation}")
                if issue.items:
                    for item in issue.items:
                        lines.append(f"      • {item}")
                    if remaining > 0:
                        hint = f" — see {issue.source_hint}" if issue.source_hint else ""
                        lines.append(f"      • … and {_fmt(remaining)} more{hint}")

    return "\n".join(lines)


def collect_issues(path: Path) -> tuple[WordnetData, list[Issue], dict] | None:
    """Parse one pre-synth file and run every check against it.

    Returns None for the CILI file, which is an infrastructure resource
    rather than a wordnet. The third element is the raw cleaner log dict
    (``{}`` if none exists) — some denominators for format_summary's %
    column need the original pre-dedup/pre-merge totals it records, which
    WordnetData (parsed from the post-processing pre-synth XML) can't
    reconstruct on its own.
    """
    data = parse_xml(path)
    if data.resource_id == "cili":
        return None
    issues = run_checks(data)
    for issue in issues:
        issue.source_hint = path.name

    # Augment with the cleaner log (written at pre-synth time)
    json_log = load_json_log(path)
    log = log_path(path)
    issues.extend(issues_from_json_log(json_log, log if log.exists() else None))

    # Augment with merge-time relation conflicts log
    reversed_rels, cycles = parse_conflicts_json(data.resource_id, path.stem)
    issues.extend(issues_from_conflicts_log(
        reversed_rels, cycles, data, xml_stem=path.stem
    ))
    transitive = transitive_issue(data.resource_id, data)
    if transitive is not None:
        issues.append(transitive)

    return data, issues, json_log


def report_file(path: Path, markdown: bool = False) -> None:
    """Parse, check, and print a report for one XML file."""
    result = collect_issues(path)
    if result is None:
        return
    data, issues, _json_log = result
    print(format_report(path, data, issues, markdown))


# Maps an issue title to the kind of denominator that makes its count
# meaningful as a proportion (e.g. "372 concepts without definitions" means
# little without knowing the wordnet has 400 concepts total). Titles not
# listed here get no percentage rather than a guessed-wrong one.
_DENOMINATOR_KEY_FOR_TITLE = {
    "Concepts without definitions": "concepts",
    "Synsets without a CILI mapping": "concepts",
    "Defined concepts with no senses in this file": "concepts",
    "Word entries with no wordforms": "entries",
    "Senses referencing undeclared entries": "senses",
    "Senses with unresolvable synset (cleaning time)": "senses",
    "POS mismatches: lexeme vs its concept": "senses",
    "Example sentences with no matching sense annotations": "examples",
    "Example sentences not matched to a sense (cleaning time)": "examples_found",
    # A cyclic SCC's node count is bounded by how many distinct concepts this
    # file's relations *reference* (mostly cili.* concepts it doesn't define
    # locally), not by how many <Synset> elements it defines — len(concepts)
    # undercounts badly for wordnets that mostly link into existing CILI
    # concepts rather than creating new ones (e.g. odwn-nl).
    "Hypernym loops (cycles in the is-a hierarchy)": "relation_graph_nodes",
    "Hypernym cycles spanning multiple wordnets": "relations",
    "Redundant hypernym relations": "relations",
    "Relations reversed relative to another wordnet": "relations",
    "Contradictory relation directions within this file": "relations",
    "Self-referential relations": "relations",
    "Non-standard relation types": "relations",
    # These two are counted at cleaning time over the full processed
    # population (CILI-mapped concepts / relations attempted before
    # dedup+skip), which the post-hoc pre-synth XML doesn't fully retain —
    # only the cleaner log's own totals match the numerator's scope.
    "POS mismatches: synset vs CILI concept": "concepts_from_cili",
    "Concept relations already covered by another wordnet": "relations_attempted",
    "Relations with incompatible POS categories": "relations_attempted",
}

_DENOMINATOR_LABEL = {
    "concepts": "concepts",
    "entries": "entries",
    "senses": "senses",
    "relations": "relations",
    "examples": "examples in this file",
    "examples_found": "examples found before conversion",
    "relation_graph_nodes": "concepts referenced by this file's relations",
    "concepts_from_cili": "concepts mapped to an existing CILI entry",
    "relations_attempted": "concept relations attempted at cleaning time",
}


def _denominator_key(title: str) -> str | None:
    """The kind of size denominator *title* should be shown as a % of, if any."""
    if title.startswith("Duplicate ") and title.endswith(" IDs"):
        kind = title[len("Duplicate "):-len(" IDs")]
        return {"concept": "concepts", "entry": "entries", "sense": "senses"}.get(kind)
    # "Unrecognised part-of-speech code" has no denominator: it's counted once
    # per raw pre-dedup Synset/LexicalEntry in the cleaner, but WordnetData's
    # concept/entry counts are post-dedup — the count can exceed both, so any
    # percentage against them would be misleading (occasionally over 100%).
    return _DENOMINATOR_KEY_FOR_TITLE.get(title)


def _relation_graph_node_count(data: WordnetData) -> int:
    """Distinct concept IDs referenced by this file's own concept relations."""
    return len({n for src, _rel, tgt in data.concept_rels for n in (src, tgt)})


def _denominator_value(key: str, data: WordnetData, issue_total: int, log: dict) -> int:
    """The actual size for *key* on this wordnet's data (and cleaner log)."""
    if key == "concepts":
        return len(data.concepts)
    if key == "entries":
        return len(data.entries)
    if key == "senses":
        return len(data.senses)
    if key == "relations":
        return len(data.concept_rels) + len(data.sense_rels)
    if key == "examples":
        return len(data.examples)
    if key == "examples_found":
        # Examples that failed conversion-time matching never made it into
        # the pre-synth file, so add the failure count back to recover the
        # original total.
        return len(data.examples) + issue_total
    if key == "relation_graph_nodes":
        return _relation_graph_node_count(data)
    if key == "concepts_from_cili":
        return log.get("statistics", {}).get("concepts", {}).get("from_cili", 0)
    if key == "relations_attempted":
        rp = log.get("relation_processing", {})
        created = log.get("statistics", {}).get("relations", {}).get(
            "concept_relations_created", 0
        )
        skipped = rp.get("skipped_existing_relations", {}).get(
            "concept_relations", {}
        ).get("count", 0)
        duplicates = rp.get("duplicates_removed", {}).get(
            "concept_relations", {}
        ).get("count", 0)
        return created + skipped + duplicates
    raise ValueError(f"unknown denominator key: {key}")


def fetch_senses_per_lemma_ranking(
    data_by_resource: dict[str, WordnetData],
) -> list[tuple[str, int, int, float]]:
    """(resource_id, senses, entries, senses_per_entry), ratio descending.

    A wordnet with an unusually high senses-per-lemma ratio (dozens or more,
    versus a healthy wordnet's low single digits) is often a sign of a
    conversion bug — e.g. one lemma being linked to every candidate synset
    from a bilingual dictionary instead of just the correct sense (this is
    exactly what was found for ancientgreek-grc: ~37.5 senses/lemma, traced
    to the upstream converter not filtering candidates by POS).
    """
    rows = []
    for resource_id, data in data_by_resource.items():
        n_entries = len(data.entries)
        n_senses = len(data.senses)
        if n_entries == 0:
            continue
        rows.append((resource_id, n_senses, n_entries, n_senses / n_entries))
    rows.sort(key=lambda r: -r[3])
    return rows


def _senses_per_lemma_section(
    data_by_resource: dict[str, WordnetData], markdown: bool
) -> list[str]:
    ranking = fetch_senses_per_lemma_ranking(data_by_resource)
    if not ranking:
        return []

    lines = []
    title = "Senses per lemma, by wordnet (highest first)"
    lines.append(f"\n## {title}" if markdown else f"\n{title}\n{'-' * len(title)}")
    note = (
        "A ratio of dozens or more usually indicates a conversion bug "
        "(e.g. a lemma linked to every dictionary-candidate synset instead "
        "of just its correct sense) rather than genuine polysemy."
    )
    lines.append(f"\n{note}" if markdown else note)

    if markdown:
        lines.append("\n| Wordnet | Senses | Lemmas (entries) | Senses/lemma |")
        lines.append("|---|---:|---:|---:|")
        lines += [
            f"| {rid} | {_fmt(senses)} | {_fmt(entries)} | {ratio:.1f} |"
            for rid, senses, entries, ratio in ranking
        ]
    else:
        lines.append("")
        lines += [
            f"    {rid:24s} {_fmt(senses):>10s} senses  "
            f"{_fmt(entries):>10s} lemmas  {ratio:6.1f}/lemma"
            for rid, senses, entries, ratio in ranking
        ]
    return lines


def format_summary(paths: list[Path], markdown: bool) -> str:
    """Aggregate issue counts across many wordnets, grouped by issue type.

    For each issue title (e.g. "Concepts without definitions"), lists every
    wordnet that has it, how many, and — where a sensible denominator exists
    — what proportion of the wordnet's own concepts/entries/senses/relations
    that represents, so a small wordnet's 50 mismatches (25% of it) doesn't
    get lost under a large wordnet's 5,000 (0.5% of it).
    """
    by_title: dict[str, dict[str, int]] = defaultdict(dict)
    severity_of: dict[str, str] = {}
    data_by_resource: dict[str, WordnetData] = {}
    log_by_resource: dict[str, dict] = {}

    for path in paths:
        if not path.exists():
            print(f"File not found: {path}", file=sys.stderr)
            continue
        result = collect_issues(path)
        if result is None:
            continue
        data, issues, json_log = result
        data_by_resource[data.resource_id] = data
        log_by_resource[data.resource_id] = json_log
        for issue in issues:
            by_title[issue.title][data.resource_id] = issue.total
            severity_of[issue.title] = issue.severity

    lines: list[str] = []
    if markdown:
        lines.append("# Cross-Wordnet Issue Summary")
    else:
        lines += ["CROSS-WORDNET ISSUE SUMMARY", "=" * 27]

    lines += _senses_per_lemma_section(data_by_resource, markdown)

    for sev in ("CRITICAL", "WARNING", "INFO"):
        titles = sorted(
            (t for t, s in severity_of.items() if s == sev),
            key=lambda t: -sum(by_title[t].values()),
        )
        if not titles:
            continue
        lines.append(f"\n## {sev}" if markdown else f"\n{sev}\n{'-' * len(sev)}")

        for title in titles:
            counts = by_title[title]
            total = sum(counts.values())
            ranked = sorted(counts.items(), key=lambda kv: -kv[1])
            denom_key = _denominator_key(title)
            denom_label = _DENOMINATOR_LABEL.get(denom_key, "") if denom_key else ""

            def pct(wn: str, n: int, denom_key: str | None = denom_key) -> str:
                data = data_by_resource.get(wn)
                if denom_key is None or data is None:
                    return ""
                size = _denominator_value(denom_key, data, n, log_by_resource.get(wn, {}))
                return f"{100 * n / size:.1f}%" if size else "—"

            if markdown:
                lines.append(
                    f"\n### {title} — {_fmt(total)} total across "
                    f"{len(counts)} wordnet(s)"
                )
                if denom_key:
                    lines.append(f"\n| Wordnet | Count | % of {denom_label} |")
                    lines.append("|---|---:|---:|")
                    lines += [f"| {wn} | {_fmt(n)} | {pct(wn, n)} |" for wn, n in ranked]
                else:
                    lines.append("\n| Wordnet | Count |")
                    lines.append("|---|---:|")
                    lines += [f"| {wn} | {_fmt(n)} |" for wn, n in ranked]
            else:
                lines.append(
                    f"\n  {title} — {_fmt(total)} total across "
                    f"{len(counts)} wordnet(s)"
                )
                if denom_key:
                    lines += [
                        f"    {wn:24s} {_fmt(n):>10s}  ({pct(wn, n)} of {denom_label})"
                        for wn, n in ranked
                    ]
                else:
                    lines += [f"    {wn:24s} {_fmt(n):>10s}" for wn, n in ranked]

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report data-quality issues in a cleaned wordnet (Step 1 output, .cyg or WN-LMF).",
    )
    parser.add_argument("files", nargs="*", type=Path, help=".cyg (or cleaned WN-LMF) file(s) to check")
    parser.add_argument("--all", action="store_true",
                        help=f"Check all *.cyg files in {CYG_DIR}")
    parser.add_argument("--md", action="store_true", help="Output in Markdown format")
    parser.add_argument("--summary", action="store_true",
                        help="Print one cross-wordnet count per issue type "
                             "instead of a per-file report (implies --all "
                             "when no files are given)")
    args = parser.parse_args()

    paths: list[Path] = list(args.files)
    if args.all or (args.summary and not paths):
        paths = sorted(p for p in CYG_DIR.glob("*.cyg") if p.stem not in ("cili", "glosstag", "mtg"))

    if not paths:
        parser.print_help()
        sys.exit(0)

    if args.summary:
        print(format_summary(paths, args.md))
        return

    for i, p in enumerate(paths):
        if not p.exists():
            print(f"File not found: {p}", file=sys.stderr)
            continue
        if i > 0:
            print()
        report_file(p, args.md)


if __name__ == "__main__":
    main()
