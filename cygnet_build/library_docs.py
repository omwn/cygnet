"""The site's pages on the main classes of the ``cyg`` library:
``web/python-docs.json``.

The names, signatures and descriptions of the members are read from the
library itself (``lib/src/cyg/core.py``: its docstrings), so the pages say
what the library does.  Here are only the order they come in, and for each
class an introduction and the examples.  A public member that no section
names, or a section that names one the class does not have, is an error.

Usage:
    uv run python -m cygnet_build.library_docs [--check]

``--check`` writes nothing, and fails if the file is out of date.  The
examples are run by ``tests/test_library_docs.py``; the output in their
comments (``library_docs_output.json``) is that of release 2026.12.22,
written by ``--record cygnet.db``.
"""

from __future__ import annotations

import argparse
import contextlib
import enum
import html
import importlib
import inspect
import io
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / 'lib' / 'src'

# What opens the database in every example.
SETUP = 'from cyg import Cygnet\n\ndb = Cygnet()'

_RELATED = ('Any relation', 'Every relation of the registry, by name.  The methods above are '
            'shortcuts for related(); db.relation_types() lists the names.')

# One page per class (and one for the module, "cyg"): a brief line for the
# Data tab, its group there ("main" or "other"), a summary (HTML), how to get
# one (code, run before the examples unless "run_get" is False, and shown
# after SETUP, or after the page's own "setup"), and sections: title, note,
# members, example (code or None).  On the site, a class name in a note, in
# a type or in <code> in a docstring links to its page.
CLASSES: dict[str, dict[str, Any]] = {
    'Cygnet': {
        'group': 'main',
        'brief': 'The database: searches, lookups by index, and what is in it.',
        'summary': 'A <strong>Cygnet</strong> is the database, open: every concept, lexeme and '
                   'sense comes from it.  <code>Cygnet()</code> downloads the newest release the '
                   'first time, keeps it in your cache directory, and checks for a newer one at '
                   'most once a day.',
        'setup': 'from cyg import Cygnet',
        'run_get': False,
        'get': '''db = Cygnet()                        # the newest release (downloaded the first time)
db = Cygnet(version="2026.12.22")    # one release
db = Cygnet("my/cygnet.db")          # a file of your own (or set CYG_DB)''',
        'sections': [
            ('Searches',
             'By a wordform of a lexeme: form matches it exactly, startswith, contains and '
             'pattern (with * and ?) a part of it.  With normalised=True they ignore case and '
             "accents, as the site's search does.  glosses() and examples() search the text.",
             ['concepts', 'lexemes', 'senses', 'glosses', 'examples'],
             '''print(db.concepts(form="dog", langs="en", pos="noun"))
print(db.lexemes(form="cafe", normalised=True)[:3])
for gloss in db.glosses("domesticated", langs="en")[:2]:
    print(gloss.concept().index, gloss.text)'''),
            ('Lookups', 'By index, as Concept.index, Lexeme.index and Sense.index give it.',
             ['concept', 'lexeme', 'sense'],
             '''print(db.concept("i46360"), db.concept("cili.i46360"))
print(db.lexeme("en:dog"))
print(db.sense("en:dog::cili.i46360"))'''),
            ('What is in it', None, ['langs', 'relation_types', 'resources'],
             '''print(len(db.langs()), db.langs()["fr"])
print([t.name for t in db.relation_types()][:4])
for resource in db.resources()[:2]:
    print(resource.code, resource.version, resource.licence)'''),
            ('The release', None,
             ['release', 'build_version', 'schema_version', 'db_path', 'upgrade'],
             'print(db.release, db.schema_version)'),
            ('Closing', 'A Cygnet is also a context manager: "with Cygnet() as db:" closes it '
             'at the end.', ['close'], None),
        ],
    },
    'Concept': {
        'group': 'main',
        'brief': 'A meaning, shared by every language: its glosses, its words and its relations.',
        'summary': 'A <strong>concept</strong> is a meaning, shared by every language: “a member '
                   'of the genus Canis” is one concept, whether the word for it is <em>dog</em>, '
                   '<em>chien</em> or <em>犬</em>.  It has one class (noun, verb, …), usually an '
                   'ILI (its number in the Collaborative Interlingual Index), glosses, and '
                   'relations to other concepts.  Each word for it is a <em>sense</em> of it.',
        'get': '''dog = db.concepts(form="dog", langs="en", pos="noun")[0]   # by a word
dog = db.concept("i46360")                                 # by its ILI
dog = db.concept("cili.i46360")                            # by its index
# also from sense.concept(), lexeme.concepts() and gloss.concept()''',
        'sections': [
            ('Identity', None, ['index', 'ili', 'pos', 'is_core'],
             '''dog = db.concept("i46360")
print(dog.index, dog.ili, dog.pos, dog.is_core)'''),
            ('Glosses and pictograms',
             'A gloss is a definition in one language.  It is a Gloss: its text is gloss.text (and '
             'what print() shows), and gloss.lang, gloss.truncated and gloss.translated_from say '
             'where it is from.',
             ['gloss', 'glosses', 'pictograms'],
             '''print(dog.gloss("en"))
for gloss in dog.glosses(["fr", "ja"]):
    print(gloss.lang, gloss.text)
print(dog.pictograms())'''),
            ('Words for it', None, ['senses', 'lexemes'],
             '''for sense in dog.senses(["fr", "zh"]):
    print(sense.lang, sense.lemma, sense.sense_number)
print([lexeme.lemma for lexeme in dog.lexemes("fr")])'''),
            ('Hypernyms and hyponyms',
             'What it is a kind of, and what is a kind of it.  A class hyponym is a kind (a poodle '
             'is a kind of dog), an instance hyponym an individual (the Thames is an instance of a '
             'river).',
             ['hypernyms', 'hyponyms', 'class_hypernyms', 'class_hyponyms',
              'instance_hypernyms', 'instance_hyponyms'],
             '''for hypernym in dog.hypernyms():
    print(hypernym.ili, hypernym.gloss("en"))
print(len(dog.hyponyms()))'''),
            ('Parts and wholes',
             'Holonyms are the wholes it belongs to, meronyms the parts that belong to it, of '
             'every kind or of one.',
             ['holonyms', 'meronyms', 'part_holonyms', 'part_meronyms',
              'member_holonyms', 'member_meronyms', 'substance_holonyms', 'substance_meronyms',
              'location_holonyms', 'location_meronyms', 'portion_holonyms', 'portion_meronyms'],
             '''car = db.concept("i51496")   # the motor vehicle
for part in car.part_meronyms()[:3]:
    print([sense.lemma for sense in part.senses("en")])'''),
            ('Opposites',
             'Between concepts; the opposites of a word (hot and cold) are the antonyms of its '
             'senses.',
             ['opposites', 'gradable_opposites', 'complementary_opposites', 'converse_opposites'],
             '''tangible = db.concept("i3230")
for concept in tangible.opposites():
    print([sense.lemma for sense in concept.senses("en")])'''),
            ('Similarity', None, ['similar', 'see_also'],
             '''fast = db.concept("i5342")
for concept in fast.similar()[:3]:
    print([sense.lemma for sense in concept.senses("en")])'''),
            ('Attributes, values and states', None,
             ['value_of', 'values', 'state_of', 'states', 'distinguished_by', 'distinguishes'],
             '''temperature = db.concept("i63340")
for value in temperature.values()[:4]:
    print([sense.lemma for sense in value.senses("en")])'''),
            ('Events', None,
             ['causes', 'caused_by', 'entails', 'entailed_by', 'subevent_of', 'subevents'],
             '''snore = db.concepts(form="snore", langs="en", pos="verb")[0]
for concept in snore.entails():
    print(concept.gloss("en"))'''),
            ('Classifiers and restrictors', None,
             ['classifier_of', 'classified_by', 'restrictor_of', 'restricted_by'], None),
            (*_RELATED, ['related', 'relations'],
             '''print(len(dog.related("hyponym_of", inverse=True)))   # as dog.hyponyms()
for relation in dog.relations("part_meronym_of"):
    print(relation.type, relation.target.ili, relation.inverse)'''),
        ],
    },
    'Lexeme': {
        'group': 'main',
        'brief': 'A word of one language: its wordforms and its senses.',
        'summary': 'A <strong>lexeme</strong> is a word of one language, with all its written '
                   'forms: English <em>run</em>, <em>ran</em>, <em>running</em>.  It has no meaning '
                   'or class of its own: those are its <em>senses</em>’, one for each concept it '
                   'can express, and they may be of several classes.  Two lexemes of a language '
                   'may share a lemma, if their other forms differ.',
        'get': '''cat = db.lexemes(form="cat", langs="en")[0]   # by a wordform (any, not only the lemma)
cat = db.lexeme("en:cat")                     # by its index
# also from sense.lexeme() and concept.lexemes()''',
        'sections': [
            ('Identity', None, ['index', 'lemma', 'lang'],
             '''for lexeme in db.lexemes(form="ran", langs="en"):
    print(lexeme.index, lexeme.lemma, lexeme.lang)'''),
            ('Wordforms',
             'all_forms() gives them as strings; wordforms() as Wordform objects, with form, rank '
             '(0 for the lemma), is_lemma, normalised_form and pronunciations().',
             ['all_forms', 'wordforms'],
             '''run = db.lexemes(form="ran", langs="en")[0]
print(run.all_forms())
for wordform in run.wordforms():
    print(wordform.form, wordform.is_lemma,
          [p.pronunciation for p in wordform.pronunciations()])'''),
            ('Meanings',
             'Its senses, or their concepts directly.  poses() gives the classes among them.',
             ['senses', 'concepts', 'poses'],
             '''chien = db.lexemes(form="chien", langs="fr")[0]
print(chien.poses())
for sense in chien.senses()[:3]:
    print(sense.pos, sense.sense_number, sense.concept().gloss("en"))'''),
        ],
    },
    'Sense': {
        'group': 'main',
        'brief': 'A word in one of its meanings: its examples, antonyms and derivations.',
        'summary': 'A <strong>sense</strong> is a word in one of its meanings: the pairing of one '
                   '<em>lexeme</em> with one <em>concept</em>.  <em>Bank</em>₁ (of a river) and '
                   '<em>bank</em>₂ (with your money) are two senses of a lexeme.  What belongs to '
                   'a word in a meaning, and not to the meaning itself, is here: its examples, '
                   'antonyms and derivations.',
        'get': '''bank = db.senses(form="bank", langs="en", pos="noun")[0]   # by a wordform
dog = db.sense("en:dog::cili.i46360")                      # by its index
# also from concept.senses() and lexeme.senses()''',
        'sections': [
            ('Identity', None, ['index', 'lemma', 'lang', 'pos', 'sense_number'],
             '''for sense in db.senses(form="bank", langs="en", pos="noun")[:2]:
    print(sense.lemma, sense.sense_number, sense.pos, sense.index)'''),
            ('Its two halves', None, ['concept', 'lexeme'],
             '''bank = db.senses(form="bank", langs="en", pos="noun")[0]
print(bank.concept().gloss("en"))
print(bank.lexeme().all_forms())'''),
            ('Examples',
             'Each is an AnnotatedString: its text, its lang, and with sense_offsets() the words '
             'of it that are tagged with a sense.',
             ['examples'],
             '''for example in bank.examples():
    print(example.text)
    for sense, start, end in example.sense_offsets():
        print(example.text[start:end], sense.index)'''),
            ('Antonyms', None,
             ['antonyms', 'gradable_antonyms', 'complementary_antonyms', 'converse_antonyms'],
             '''hot = db.senses(form="hot", langs="en", pos="adj")[0]
print([sense.lemma for sense in hot.antonyms()])'''),
            ('Similarity', None, ['similar', 'see_also'],
             '''act = db.sense("en:act::cili.i33603")
print([sense.lemma for sense in act.see_also()])'''),
            ('Extended meanings',
             'How one sense of a word comes from another: by metaphor, by metonymy, or by becoming '
             'more general or more specific.',
             ['extension_of', 'extensions', 'metaphor_of', 'metaphors', 'metonym_of', 'metonyms',
              'synecdoche_of', 'synecdoches', 'generalisation_of', 'generalisations',
              'specialisation_of', 'specialisations'],
             None),
            ('Derivations',
             'Words formed from one another, in the meanings they share.',
             ['derivations', 'zero_derivations', 'morphological_derivations',
              'pertainym_of', 'pertainyms'],
             '''deliver = db.senses(form="deliver", langs="en", pos="verb")[0]
print([(sense.lemma, sense.pos.value) for sense in deliver.derivations()])'''),
            (*_RELATED, ['related', 'relations'],
             '''print([sense.lemma for sense in hot.related("antonym")])   # as hot.antonyms()
for relation in hot.relations():
    print(relation.type, relation.target.lemma, relation.inverse)'''),
        ],
    },
    'Wordform': {
        'brief': 'A written form of a lexeme: its lemma or a variant, with its pronunciations.',
        'summary': 'A <strong>wordform</strong> is one way a lexeme is written: its lemma '
                   '(<em>run</em>) or a variant (<em>ran</em>, <em>runs</em>).',
        'get': '''run = db.lexemes(form="ran", langs="en")[0]
wordforms = run.wordforms()   # the lemma first''',
        'sections': [
            ('The form', None, ['form', 'normalised_form', 'rank', 'is_lemma'],
             '''for wordform in wordforms:
    print(wordform.form, wordform.rank, wordform.is_lemma, wordform.normalised_form)'''),
            ('Pronunciations', None, ['pronunciations'],
             '''dog = db.lexeme("en:dog").wordforms()[0]
print([p.pronunciation for p in dog.pronunciations()])'''),
        ],
    },
    'Gloss': {
        'brief': 'The definition of a concept in one language, with the words tagged in it.',
        'summary': 'A <strong>gloss</strong> is the definition of a concept in one language: a '
                   'concept has at most one in each.  Some have their words tagged with the '
                   'senses they are used in, and some were machine-translated from another '
                   'language.  A Gloss is an <code>AnnotatedString</code>, with more.',
        'get': '''dog = db.concept("i46360")
gloss = dog.gloss("en")                # or None
glosses = dog.glosses(["en", "fr"])    # by language
# also from db.glosses(text)''',
        'sections': [
            ('The text', 'print(gloss) shows its text.',
             ['text', 'lang', 'truncated', 'translated_from'],
             '''print(gloss.lang, gloss.text)
print(gloss.truncated, gloss.translated_from)'''),
            ('Its concept', None, ['concept'], 'print(gloss.concept().index)'),
            ('Tagged words', 'Each is (sense, start, end), with gloss.text[start:end] the word.',
             ['sense_offsets'],
             '''for sense, start, end in gloss.sense_offsets()[:4]:
    print(gloss.text[start:end], sense.index)'''),
        ],
    },
    'AnnotatedString': {
        'brief': 'An example sentence, with the words tagged in it.',
        'summary': 'An <strong>AnnotatedString</strong> is a text whose words may be tagged with '
                   'the senses they are used in.  The examples of a sense are AnnotatedStrings; '
                   'so are glosses (a <code>Gloss</code> is one, with more).',
        'get': '''bank = db.senses(form="bank", langs="en", pos="noun")[0]
examples = bank.examples()
# also from db.examples(text)''',
        'sections': [
            ('The text', 'print(example) shows its text.', ['text', 'lang'],
             '''for example in examples[:2]:
    print(example.lang, example.text)'''),
            ('Tagged words', 'Each is (sense, start, end), with example.text[start:end] the '
             'word.  An example of a sense has that sense among them.', ['sense_offsets'],
             '''example = examples[0]
for sense, start, end in example.sense_offsets()[:4]:
    print(example.text[start:end], sense.index)'''),
        ],
    },
    'Relation': {
        'brief': 'One relation of a concept or a sense, as seen from it.',
        'summary': 'A <strong>Relation</strong> is what <code>relations()</code> gives, on a '
                   '<code>Concept</code> or a <code>Sense</code>: the relation type, the concept '
                   'or sense at the other end, and whether it is the other way round.  It is a '
                   'named tuple.',
        'get': '''dog = db.concept("i46360")
relations = dog.relations()               # every relation, both ways
hypernyms = dog.relations("hyponym_of")   # of a type and its subtypes''',
        'sections': [
            ('Fields', None, ['type', 'target', 'inverse'],
             '''for relation in relations[:3]:
    print(relation.type, relation.target.index, relation.inverse)'''),
        ],
    },
    'RelationType': {
        'brief': 'A relation type: its name, its parent and whether it is symmetric.',
        'summary': 'A <strong>RelationType</strong> is one of the relation types of the '
                   'registry.  They form a hierarchy: <em>part_meronym_of</em> is a subtype of '
                   '<em>meronym_of</em>, and a query of a type covers its subtypes.  It is a '
                   'named tuple.',
        'get': 'types = db.relation_types()   # parents before their subtypes',
        'sections': [
            ('Fields', None, ['name', 'parent', 'symmetric'],
             '''for t in types[:5]:
    print(t.name, t.parent, t.symmetric)'''),
        ],
    },
    'Pronunciation': {
        'brief': 'A pronunciation of a wordform.',
        'summary': 'A <strong>Pronunciation</strong> is how a wordform is said, as its wordnet '
                   'gives it.  It is a named tuple.',
        'get': '''dog = db.lexeme("en:dog").wordforms()[0]
pronunciations = dog.pronunciations()''',
        'sections': [
            ('Fields', None, ['pronunciation', 'variety', 'audio'],
             '''for p in pronunciations[:3]:
    print(p.pronunciation, p.variety, p.audio)'''),
        ],
    },
    'Resource': {
        'brief': 'A wordnet or other resource merged into Cygnet, with its licence.',
        'summary': 'A <strong>Resource</strong> is one of the resources merged into the '
                   'database: a wordnet, the Collaborative Interlingual Index, or the '
                   'machine-translated glosses.  It is a named tuple.',
        'get': 'resources = db.resources()',
        'sections': [
            ('What it is', None, ['code', 'label', 'version', 'lang', 'url'],
             '''for r in resources[:3]:
    print(r.code, r.version, r.lang, r.label)'''),
            ('Licence and citation', None, ['licence', 'licence_url', 'citation', 'email'],
             'print(resources[0].licence, resources[0].licence_url)'),
            ('Size', None, ['concept_count', 'sense_count'],
             'print([(r.code, r.concept_count) for r in resources[:3]])'),
        ],
    },
    'Class': {
        'brief': 'The class of a concept: noun, verb, adjective, …',
        'summary': 'A concept has one <strong>class</strong>, its <code>pos</code>, and its senses '
                   'have it too.  The members are strings, so <code>concept.pos == "noun"</code> '
                   'holds, and an argument <code>pos=</code> takes either.',
        'get': '''from cyg import Class

pos = db.concept("i46360").pos   # Class.NOUN''',
        'sections': [
            ('Members', None,
             ['NOUN', 'VERB', 'ADJ', 'ADV', 'ADP', 'CCONJ', 'SCONJ', 'NREF', 'NUM', 'DET',
              'PROPN', 'AUX', 'PRON', 'PART', 'PUNCT', 'SYM', 'PHRASE'],
             '''print(pos, pos is Class.NOUN, pos == "noun")
print(len(db.concepts(form="run", langs="en", pos=Class.VERB)))'''),
        ],
    },
    'cyg': {
        'brief': 'The module: the releases, the cache, the schema version and the errors.',
        'summary': 'Besides its classes, the <strong>cyg</strong> module has functions for the '
                   'releases of the database and the cache they are kept in, and the errors it '
                   'raises when there is no database to be had.',
        'setup': '',
        'get_title': 'Importing it',
        'get': 'import cyg',
        'sections': [
            ('Releases', 'A Cygnet opens the newest release this version of cyg can read.',
             ['releases', 'latest_release', 'SCHEMA_VERSION'], 'print(cyg.SCHEMA_VERSION)'),
            ('The cache', None, ['prune_cache'], None),
            ('Errors', 'A DatabaseNotFoundError or a DownloadError is a DatabaseError.',
             ['DatabaseError', 'DatabaseNotFoundError', 'DownloadError'],
             '''try:
    cyg.Cygnet("no/such.db", download=False)
except cyg.DatabaseError as error:
    print(type(error).__name__)'''),
        ],
    },
}
# The page of the module: its members are the names of cyg.__all__ that
# have no page of their own.
MODULE = 'cyg'
# The output of each example, by class and section, as comments after it.
OUTPUT_FILE = Path(__file__).with_name('library_docs_output.json')


MAX_LINES, MAX_WIDTH = 6, 100


def run_examples(db: Any) -> dict[str, dict[str, list[str]]]:
    """Run every example, in the order of its page; what each printed, in
    lines, by class and section.

    Args:
        db: A cyg.Cygnet.
    """
    printed: dict[str, dict[str, list[str]]] = {}
    for name, page in CLASSES.items():
        namespace = {'db': db}
        if page.get('run_get', True):
            exec(page['get'], namespace)  # noqa: S102 (the code above)
        for title, _, _, example in page['sections']:
            if example:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    exec(example, namespace)  # noqa: S102
                printed.setdefault(name, {})[title] = out.getvalue().rstrip().split('\n')
    return printed


def _shortened(lines: list[str]) -> list[str]:
    lines = [f'{line[:MAX_WIDTH].rstrip()} ...' if len(line) > MAX_WIDTH else line for line in lines]
    return [*lines[:MAX_LINES - 1], '...'] if len(lines) > MAX_LINES else lines


def _core() -> Any:
    """The library's module, imported from the checkout."""
    sys.path.insert(0, str(LIB))
    try:
        return importlib.import_module('cyg.core')
    finally:
        sys.path.remove(str(LIB))


def _package() -> Any:
    """The library's package, ``cyg``, imported from the checkout."""
    _core()
    return sys.modules['cyg']


def _own(cls: type, name: str) -> bool:
    """Whether ``name`` is defined by the library (not by tuple, str, Enum, ...)."""
    return any(name in vars(k) for k in cls.__mro__ if k.__module__.startswith('cyg'))


def members(cls: type) -> dict[str, Any]:
    """The public members of a class, by name, inherited ones too, but not
    those of the built-in classes it extends (tuple, str, Enum)."""
    found = {}
    for name in dir(cls):
        if not name.startswith('_') and _own(cls, name):
            member = inspect.getattr_static(cls, name)
            found[name] = getattr(cls, name) if isinstance(cls, type) and issubclass(
                cls, enum.Enum) else member
    return found


def module_members() -> dict[str, Any]:
    """The members of the module's page: the names of ``cyg.__all__`` that
    have no page of their own."""
    cyg = _package()
    return {name: getattr(cyg, name) for name in cyg.__all__
            if name not in CLASSES and not name.startswith('_')}


def _prose(text: str) -> str:
    """Docstring prose as HTML: ``code``, and :class:`names`, in <code>."""
    text = html.escape(re.sub(r'\s+', ' ', text).strip(), quote=False)
    text = re.sub(r'``(.+?)``', r'<code>\1</code>', text)
    text = re.sub(r':\w+:`(.+?)`', r'<code>\1</code>', text)
    return re.sub(r'(?<!["\w])(https?://[^\s)<]+)', r'<a href="\1">\1</a>', text)


def _items(body: str) -> list[list[str]]:
    """The ``name: text`` items of a docstring section, the text in HTML."""
    return [[part.split(':', 1)[0], _prose(part.split(':', 1)[1])]
            for part in re.split(r'\n(?=\S)', inspect.cleandoc(body))]


def _docstring(doc: str) -> dict[str, Any]:
    """A docstring's paragraphs, arguments, result, errors and attributes, in HTML."""
    head, *rest = re.split(r'^(Args|Returns|Raises|Attributes):\n', doc, flags=re.MULTILINE)
    found: dict[str, Any] = {'text': [_prose(p) for p in head.strip().split('\n\n')]}
    for name, body in zip(rest[::2], rest[1::2], strict=True):
        if name == 'Returns':
            found['returns'] = _prose(inspect.cleandoc(body))
        else:
            found[name.lower()] = _items(body)
    return found


def _type(annotation: str) -> str:
    """An annotation as a reader needs it: the library's aliases spelled out."""
    return (annotation.replace('Langs', 'str | Iterable[str] | None')
            .replace('PosArg', 'Class | str | None')
            .replace('list[Any]', 'list'))


def _constant_doc(module: Any, name: str) -> str:
    """The ``#:`` comment before ``name = ...`` in the module's source."""
    lines = inspect.getsource(module).split('\n')
    at = next(i for i, line in enumerate(lines) if line.startswith(f'{name} ='))
    doc = []
    while at and lines[at - 1].startswith('#:'):
        at -= 1
        doc.insert(0, lines[at][2:].strip())
    return ' '.join(doc)


def _attribute(name: str, cls: type, kind: str, value: Any = None) -> dict[str, Any]:
    """A named tuple's field or an enum's member, described by its class's
    docstring (``Attributes:``)."""
    described = dict(_docstring(inspect.getdoc(cls) or '').get('attributes', []))
    if name not in described:
        raise ValueError(f'{cls.__name__}.{name} is not in its docstring\'s Attributes')
    annotation = cls.__annotations__.get(name, cls.__name__)
    annotation = getattr(annotation, '__forward_arg__', annotation)   # a ForwardRef on Python 3.9
    entry = {'name': name, 'kind': kind, 'type': _type(str(annotation)),
             'text': [described[name]]}
    if value is not None:
        entry['value'] = json.dumps(value)
    return entry


def _member(name: str, member: Any, owner: Any) -> dict[str, Any]:
    """The entry of one member of a class (or of the module) for the page."""
    owner_name = getattr(owner, '__name__', str(owner))
    if isinstance(member, enum.Enum):
        return _attribute(name, owner, 'value', member.value)
    if type(member).__name__ == '_tuplegetter':
        return _attribute(name, owner, 'field')
    if inspect.isclass(member) and issubclass(member, BaseException):
        return {'name': name, 'kind': 'error', 'type': member.__bases__[0].__name__,
                **_docstring(inspect.getdoc(member) or '')}
    if not callable(member) and not isinstance(member, property):
        source = next(m for m in _modules() if _has_line(m, name))
        return {'name': name, 'kind': 'constant', 'type': type(member).__name__,
                'value': json.dumps(member), 'text': [_prose(_constant_doc(source, name))]}
    is_property = isinstance(member, property)
    function = member.fget if is_property else member
    signature = inspect.signature(function)
    doc = inspect.getdoc(member)
    if not doc:
        raise ValueError(f'{owner_name}.{name} has no docstring')
    kind = 'property' if is_property else 'function' if inspect.ismodule(owner) else 'method'
    entry = {'name': name, 'kind': kind,
             'type': _type(str(signature.return_annotation)), **_docstring(doc)}
    if not is_property:
        entry['params'] = []
        for param in list(signature.parameters.values())[0 if kind == 'function' else 1:]:
            if param.kind is param.KEYWORD_ONLY and '*' not in entry['params']:
                entry['params'].append('*')
            entry['params'].append(f'{param.name}: {_type(str(param.annotation))}{_default(param)}')
    return entry


def _default(param: inspect.Parameter) -> str:
    if param.default is param.empty:
        return ''
    return f' = {json.dumps(param.default) if isinstance(param.default, str) else param.default}'


def _modules() -> list[Any]:
    """The library's modules."""
    return [module for name, module in sys.modules.items()
            if name == 'cyg' or name.startswith('cyg.')]


def _has_line(module: Any, name: str) -> bool:
    try:
        return any(line.startswith(f'{name} =') for line in inspect.getsource(module).split('\n'))
    except (OSError, TypeError):
        return False


def build() -> dict[str, Any]:
    """The contents of python-docs.json.

    Raises:
        ValueError: If the sections of a page do not name each of its
            public members once, or a member has no docstring.
    """
    core = _core()
    cyg = _package()
    outputs = json.loads(OUTPUT_FILE.read_text(encoding='utf-8')) if OUTPUT_FILE.exists() else {}
    pages = []
    for name, page in CLASSES.items():
        owner = cyg if name == MODULE else getattr(core, name)
        found = module_members() if name == MODULE else members(owner)
        named = [m for _, _, ms, _ in page['sections'] for m in ms]
        problems = {'missing': set(found) - set(named), 'unknown': set(named) - set(found),
                    'twice': {m for m in named if named.count(m) > 1}}
        if any(problems.values()):
            raise ValueError(f'{name}: ' + '; '.join(
                f'{k} {sorted(v)}' for k, v in problems.items() if v))
        sections = []
        for title, note, names, example in page['sections']:
            section = {'title': title, 'members': [_member(m, found[m], owner) for m in names]}
            if note:
                section['note'] = note
            if example:
                section['example'] = example
                output = outputs.get(name, {}).get(title)
                if output:
                    section['example'] += ''.join(f'\n# {line}' for line in output)
            sections.append(section)
        entry = {'name': name, 'slug': name.lower(), 'group': page.get('group', 'other'),
                 'brief': page['brief'], 'summary': page['summary'], 'get': page['get'],
                 'sections': sections}
        for key in ('setup', 'get_title'):
            if key in page:
                entry[key] = page[key]
        pages.append(entry)
    return {'setup': SETUP, 'classes': pages}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--output', type=Path, default=ROOT / 'web' / 'python-docs.json')
    parser.add_argument('--check', action='store_true',
                        help='write nothing; fail if the output is out of date')
    parser.add_argument('--record', type=Path, metavar='DB',
                        help='first run the examples on this cygnet.db, and keep their output')
    args = parser.parse_args(argv)
    if args.record:
        printed = run_examples(_core().Cygnet(db_path=str(args.record)))
        OUTPUT_FILE.write_text(json.dumps(
            {c: {t: _shortened(lines) for t, lines in p.items()} for c, p in printed.items()},
            ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    try:
        text = json.dumps(build(), ensure_ascii=False, indent=1) + '\n'
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.check:
        if args.output.exists() and args.output.read_text(encoding='utf-8') == text:
            return 0
        print(f'{args.output} is out of date: run python -m cygnet_build.library_docs',
              file=sys.stderr)
        return 1
    args.output.write_text(text, encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
