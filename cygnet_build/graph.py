"""The concept-relation graph file the web UI's path finder reads.

``MergeBuilder.write_relation_graph()`` writes it; this module holds the
format's constants and a reader, with the page's search over it, for
tests and for anyone who wants the graph outside the page.

The file, ``graph-<version>.bin.gz``, is one gzip member of little-endian
arrays::

    uint32  magic ("CYGR"), format (1), nodes, links
    uint32  ids[nodes]          concept rowids, increasing
    uint32  starts[nodes + 1]   where each node's links begin
    uint32  targets[links]      the neighbour, as an index into ids
    uint16  types[links]        index into the manifest's list of relation
                                type names, plus REVERSED if the relation
                                is stored from the neighbour only

The graph is undirected: a node's links are the concepts it has a relation
to and those that have one to it, each neighbour once.
"""

import gzip
import sys
from array import array
from dataclasses import dataclass
from pathlib import Path

MAGIC = 0x52475943
FORMAT = 1
REVERSED = 0x8000
MAX_DEPTH = 12  # as the page: "No path found within 12 steps"


@dataclass(frozen=True)
class RelationGraph:
    """A relation graph read back from its file.

    Attributes:
        ids: Concept rowids, increasing; a node is an index into this.
        starts: Where each node's links begin; one more entry than ``ids``.
        targets: The neighbour of each link, as a node.
        types: The type code of each link (see the module docstring).
    """
    ids: array
    starts: array
    targets: array
    types: array

    def links(self, node: int) -> list[tuple[int, int]]:
        """Return a node's links.

        Args:
            node: The node, as an index into ``ids``.

        Returns:
            ``(neighbour, type code)`` pairs, by increasing neighbour.
        """
        span = range(self.starts[node], self.starts[node + 1])
        return [(self.targets[n], self.types[n]) for n in span]


def read_relation_graph(path: Path) -> RelationGraph:
    """Read a relation graph file.

    Args:
        path: The ``graph-<version>.bin.gz`` file.

    Returns:
        The graph.

    Raises:
        ValueError: If the file is not a relation graph of this format.
    """
    data = gzip.decompress(Path(path).read_bytes())
    header = _array('I', data[:16])
    if len(header) != 4 or header[0] != MAGIC or header[1] != FORMAT:
        raise ValueError(f'{path} is not a relation graph of format {FORMAT}')
    nodes, links = header[2], header[3]
    sizes = [('I', nodes), ('I', nodes + 1), ('I', links), ('H', links)]
    arrays, at = [], 16
    for code, count in sizes:
        size = count * array(code).itemsize
        arrays.append(_array(code, data[at:at + size]))
        at += size
    if at != len(data):
        raise ValueError(f'{path}: {len(data)} bytes, expected {at}')
    return RelationGraph(*arrays)


def _array(code: str, data: bytes) -> array:
    values = array(code)
    values.frombytes(data)
    if sys.byteorder != 'little':
        values.byteswap()
    return values


def shortest_path(graph: RelationGraph, source: int, target: int) -> list[tuple[int, int | None]] | None:
    """Find a shortest path between two concepts, as the page does.

    A breadth-first search over the undirected graph, at most
    ``MAX_DEPTH`` steps deep.

    Args:
        graph: The relation graph.
        source: The concept rowid to start from.
        target: The concept rowid to reach.

    Returns:
        ``(concept rowid, type code)`` pairs from source to target, where
        the code is that of the link taken to reach the concept (``None``
        for the source); ``None`` if either concept is not in the graph or
        there is no path within ``MAX_DEPTH`` steps.
    """
    index = {rowid: node for node, rowid in enumerate(graph.ids)}
    if source not in index or target not in index:
        return None
    start, goal = index[source], index[target]
    reached: dict[int, tuple[int | None, int | None]] = {start: (None, None)}
    frontier = [start]
    for _ in range(MAX_DEPTH):
        if goal in reached or not frontier:
            break
        following = []
        for node in frontier:
            for neighbour, code in graph.links(node):
                if neighbour not in reached:
                    reached[neighbour] = (node, code)
                    following.append(neighbour)
        frontier = following
    if goal not in reached:
        return None
    path: list[tuple[int, int | None]] = []
    node: int | None = goal
    while node is not None:
        previous, code = reached[node]
        path.append((graph.ids[node], code))
        node = previous
    return path[::-1]
