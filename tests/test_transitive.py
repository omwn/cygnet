"""Tests for MergeBuilder.remove_transitive_hyponymy(): the transitive
reduction of the hyponymy hierarchy (Cygnet paper, section 4: "if concept
A is connected to B, and B is connected to C, then if an edge exists
directly from A to C we remove it")."""

import random
import time
from pathlib import Path

from cygnet_build.format import cyg
from cygnet_build.merge import MergeBuilder

P = [cyg.Provenance('wn-x', '1.0')]

reduce = MergeBuilder._transitive_edges


def _merge(tmp_path: Path, records: list) -> tuple[MergeBuilder, int]:
    path = cyg.write_cyg(tmp_path / 'wn-x.cyg', cyg.Header('wn-x', 'X', '1.0', 'en'), records)
    b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
    b.share_concepts([path])
    b.process_file(path)
    b.create_indexes()
    b.remove_cross_class_hyponymy()
    return b, b.remove_transitive_hyponymy()


def _concepts(*names: str) -> list[cyg.Concept]:
    return [cyg.Concept(f'wn-x.{n}', 'noun', provenance=P) for n in names]


def _rel(source: str, target: str, rel: str = 'class_hyponym_of') -> cyg.Relation:
    return cyg.Relation('concept', rel, f'wn-x.{source}', f'wn-x.{target}', provenance=P)


def _hyponymy(b: MergeBuilder) -> set[tuple[str, str, str]]:
    return set(b.cur.execute('''
        SELECT s.id, t.type, o.id FROM concept_relations r
        JOIN relation_types t ON t.rowid = r.type_rowid
        JOIN concepts s ON s.rowid = r.source_rowid JOIN concepts o ON o.rowid = r.target_rowid'''))


# ------------------------------------------------------------ the graph alone


def test_a_shortcut_goes():
    """a -> b -> c and a -> c: a -> c goes, with the path that implies it."""
    assert reduce({1: [2, 3], 2: [3]}) == [(1, 3, [1, 2, 3])]


def test_a_diamond_loses_nothing():
    """a under b and c, both under d: no edge is implied by another path."""
    assert reduce({1: [2, 3], 2: [4], 3: [4]}) == []


def test_a_diamond_with_a_shortcut():
    """The diamond, and a directly under d: a -> d goes."""
    (src, tgt, path), = reduce({1: [2, 3, 4], 2: [4], 3: [4]})
    assert (src, tgt) == (1, 4)
    assert path in ([1, 2, 4], [1, 3, 4])


def test_a_long_chain_loses_every_shortcut():
    """A chain 0 -> 1 -> ... -> 9 with every node also directly under
    every node above it: only the chain is left."""
    graph = {i: list(range(i + 1, 10)) for i in range(9)}
    found = reduce(graph)
    assert len(found) == sum(range(1, 9))     # all but the chain's 9 edges
    assert {(s, t) for s, t, _p in found} == {(s, t) for s in range(9)
                                               for t in range(s + 2, 10)}
    for src, tgt, path in found:
        assert path[0] == src and path[-1] == tgt and len(path) > 2
        assert all(b in graph[a] for a, b in zip(path, path[1:]))


def test_two_parents_neither_implied():
    assert reduce({1: [2, 3]}) == []


def test_the_reduction_keeps_every_ancestor():
    """On a random DAG, removing what is found keeps each node's ancestors
    and leaves nothing more to remove."""
    rng = random.Random(1)
    graph = {n: sorted(set(rng.sample(range(n), min(n, rng.randint(1, 4))))) for n in range(1, 300)}

    def ancestors(g):
        memo: dict[int, set[int]] = {}
        for n in range(300):
            memo[n] = set()
            for up in g.get(n, ()):
                memo[n] |= {up} | memo[up]
        return memo

    gone = {(s, t) for s, t, _p in reduce(graph)}
    assert gone
    reduced = {n: [up for up in ups if (n, up) not in gone] for n, ups in graph.items()}
    assert ancestors(reduced) == ancestors(graph)
    assert reduce(reduced) == []


def test_two_hundred_thousand_concepts_take_seconds():
    """A hierarchy of the build's size: 200,000 concepts, each under one made
    before it, 5% under another too, 3% also directly under a grandparent
    (about 1.5 s on a laptop)."""
    rng = random.Random(0)
    graph: dict[int, list[int]] = {}
    for n in range(1, 200_000):
        parent = rng.randrange(max(0, n - 20_000), n)
        ups = {parent}
        while rng.random() < 0.05:
            ups.add(rng.randrange(n))
        if rng.random() < 0.03 and graph.get(parent):
            ups.add(graph[parent][0])
        graph[n] = sorted(ups)
    start = time.perf_counter()
    found = reduce(graph)
    assert time.perf_counter() - start < 30
    assert len(found) > 5000


# ------------------------------------------------------------ in the merge


def test_the_merge_removes_a_shortcut(tmp_path):
    b, removed = _merge(tmp_path, [*_concepts('a', 'b', 'c'),
                                   _rel('a', 'b'), _rel('b', 'c'), _rel('a', 'c')])
    assert removed == 1
    assert _hyponymy(b) == {('wn-x.a', 'class_hyponym_of', 'wn-x.b'),
                            ('wn-x.b', 'class_hyponym_of', 'wn-x.c')}
    record, = b._conflicts['transitive']
    assert record == {'resource_id': 'wn-x', 'src': 'wn-x.a', 'rel': 'class_hyponym_of',
                      'tgt': 'wn-x.c', 'chain': ['wn-x.a', 'wn-x.b', 'wn-x.c'],
                      'within_resource': True}
    assert b.n_concept_rels == 2


def test_the_merge_keeps_a_diamond(tmp_path):
    _b, removed = _merge(tmp_path, [*_concepts('a', 'b', 'c', 'd'), _rel('a', 'b'),
                                    _rel('a', 'c'), _rel('b', 'd'), _rel('c', 'd')])
    assert removed == 0


def test_the_hyponymy_types_are_one_family(tmp_path):
    """a instance of b, b a kind of c: a's direct relation to c goes,
    whether a class or an instance one (both rows of the pair go); an
    untyped hyponym_of path makes one redundant too.  Other relations do
    not count as a path."""
    b, removed = _merge(tmp_path, [
        *_concepts('a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'),
        _rel('a', 'b', 'instance_hyponym_of'), _rel('b', 'c'),
        _rel('a', 'c'), _rel('a', 'c', 'instance_hyponym_of'),
        _rel('d', 'e', 'hyponym_of'), _rel('e', 'f'), _rel('d', 'f', 'instance_hyponym_of'),
        _rel('g', 'h'), _rel('g', 'c', 'part_meronym_of'), _rel('c', 'h', 'part_meronym_of'),
    ])
    assert removed == 3
    assert _hyponymy(b) == {
        ('wn-x.a', 'instance_hyponym_of', 'wn-x.b'), ('wn-x.b', 'class_hyponym_of', 'wn-x.c'),
        ('wn-x.d', 'hyponym_of', 'wn-x.e'), ('wn-x.e', 'class_hyponym_of', 'wn-x.f'),
        ('wn-x.g', 'class_hyponym_of', 'wn-x.h'),
        ('wn-x.g', 'part_meronym_of', 'wn-x.c'), ('wn-x.c', 'part_meronym_of', 'wn-x.h')}
