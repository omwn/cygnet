"""cyg: query the Cygnet multilingual wordnet database.

Cyg is a small, dependency-free Python library that queries `Cygnet`_, a
merged multilingual wordnet.  It downloads the database on first use and
exposes the Cygnet paper's model: concepts (with a class), lexemes and
their wordforms, senses, glosses and examples, and the concept and sense
relations between them.

Basic usage::

    from cyg import Cygnet

    db = Cygnet()
    for concept in db.concepts(form="cheek", langs="en"):
        print(concept.ili, concept.pos, concept.gloss("en"))
        print(concept.hypernyms(), concept.holonyms())
        for sense in concept.senses("en"):
            print(sense.lemma, sense.sense_number)

.. _Cygnet: https://github.com/omwn/cygnet
"""

from __future__ import annotations

from .core import (
    AnnotatedString,
    Class,
    Concept,
    Cygnet,
    Gloss,
    Lexeme,
    Pronunciation,
    Relation,
    RelationType,
    Resource,
    Sense,
    Wordform,
)
from .storage import (
    SCHEMA_VERSION,
    DatabaseError,
    DatabaseNotFoundError,
    DownloadError,
    latest_release,
    prune_cache,
    releases,
)

__version__ = "0.1.1"

__all__ = [
    "SCHEMA_VERSION",
    "AnnotatedString",
    "Class",
    "Concept",
    "Cygnet",
    "DatabaseError",
    "DatabaseNotFoundError",
    "DownloadError",
    "Gloss",
    "Lexeme",
    "Pronunciation",
    "Relation",
    "RelationType",
    "Resource",
    "Sense",
    "Wordform",
    "__version__",
    "latest_release",
    "prune_cache",
    "releases",
]
