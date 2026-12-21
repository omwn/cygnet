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
comments (``library_docs_output.json``) is that of release 2026.12.19,
written by ``--record cygnet.db``.
"""

from __future__ import annotations

import argparse
import contextlib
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

# class: summary (HTML), how to get one (code), and sections: title, note,
# members, example (code or None).
CLASSES: dict[str, dict[str, Any]] = {
    'Concept': {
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
            ('Identity', None, ['index', 'ili', 'pos', 'is_core', 'id'],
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
            ('Identity', None, ['index', 'lemma', 'lang', 'id'],
             '''for lexeme in db.lexemes(form="ran", langs="en"):
    print(lexeme.index, lexeme.lemma, lexeme.lang)'''),
            ('Wordforms',
             'all_forms() gives them as strings; wordforms() as Wordform objects, with form, rank '
             '(0 for the lemma), is_lemma, normalized_form and pronunciations().',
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
            ('Identity', None, ['index', 'lemma', 'lang', 'pos', 'sense_number', 'id'],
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
              'synecdoche_of', 'synecdoches', 'generalization_of', 'generalizations',
              'specialization_of', 'specializations'],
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
}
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


def members(cls: type) -> dict[str, Any]:
    """The public members of a class, by name, inherited ones too."""
    return {name: inspect.getattr_static(cls, name) for name in dir(cls)
            if not name.startswith('_')}


def _prose(text: str) -> str:
    """Docstring prose as HTML: ``code``, and :class:`names`, in <code>."""
    text = html.escape(re.sub(r'\s+', ' ', text).strip(), quote=False)
    text = re.sub(r'``(.+?)``', r'<code>\1</code>', text)
    text = re.sub(r':\w+:`(.+?)`', r'<code>\1</code>', text)
    return re.sub(r'(?<!["\w])(https?://[^\s)<]+)', r'<a href="\1">\1</a>', text)


def _docstring(doc: str) -> dict[str, Any]:
    """A docstring's paragraphs, arguments, result and errors, in HTML."""
    head, *rest = re.split(r'^(Args|Returns|Raises):\n', doc, flags=re.MULTILINE)
    found: dict[str, Any] = {'text': [_prose(p) for p in head.strip().split('\n\n')]}
    for name, body in zip(rest[::2], rest[1::2], strict=True):
        body = inspect.cleandoc(body)
        if name == 'Returns':
            found['returns'] = _prose(body)
        else:
            items = re.split(r'\n(?=\S)', body)
            found[name.lower()] = [[part.split(':', 1)[0], _prose(part.split(':', 1)[1])]
                                   for part in items]
    return found


def _type(annotation: str) -> str:
    """An annotation as a reader needs it: the library's aliases spelled out."""
    return (annotation.replace('Langs', 'str | Iterable[str] | None')
            .replace('list[Any]', 'list'))


def _member(name: str, member: Any, cls_name: str) -> dict[str, Any]:
    is_property = isinstance(member, property)
    signature = inspect.signature(member.fget if is_property else member)
    doc = inspect.getdoc(member)
    if not doc:
        raise ValueError(f'{cls_name}.{name} has no docstring')
    entry = {'name': name, 'kind': 'property' if is_property else 'method',
             'type': _type(str(signature.return_annotation)), **_docstring(doc)}
    if not is_property:
        entry['params'] = [
            f'{p.name}: {_type(str(p.annotation))}'
            + ('' if p.default is p.empty else f' = {json.dumps(p.default) if isinstance(p.default, str) else p.default}')
            for p in list(signature.parameters.values())[1:]]
    return entry


def build() -> dict[str, Any]:
    """The contents of python-docs.json.

    Raises:
        ValueError: If the sections of a class do not name each of its
            public members once, or a member has no docstring.
    """
    core = _core()
    outputs = json.loads(OUTPUT_FILE.read_text(encoding='utf-8')) if OUTPUT_FILE.exists() else {}
    pages = []
    for name, page in CLASSES.items():
        found = members(getattr(core, name))
        named = [m for _, _, ms, _ in page['sections'] for m in ms]
        problems = {'missing': set(found) - set(named), 'unknown': set(named) - set(found),
                    'twice': {m for m in named if named.count(m) > 1}}
        if any(problems.values()):
            raise ValueError(f'{name}: ' + '; '.join(
                f'{k} {sorted(v)}' for k, v in problems.items() if v))
        sections = []
        for title, note, names, example in page['sections']:
            section = {'title': title, 'members': [_member(m, found[m], name) for m in names]}
            if note:
                section['note'] = note
            if example:
                section['example'] = example
                output = outputs.get(name, {}).get(title)
                if output:
                    section['example'] += ''.join(f'\n# {line}' for line in output)
            sections.append(section)
        pages.append({'name': name, 'slug': name.lower(), 'brief': page['brief'],
                      'summary': page['summary'],
                      'get': page['get'], 'sections': sections})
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
