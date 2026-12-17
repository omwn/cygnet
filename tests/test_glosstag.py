"""Tests for the GlossTag layer, the sense-tagged English glosses:
cygnet_build/glosstag.py, Steps 2 and 3 (cygnet_build/steps/
02_extract_glosstag.py, 03_glosstag_layer.py), and how the merge keeps a
concept's English gloss (merge.ENGLISH_GLOSS_PRIORITY)."""

import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from conftest import build_test_db

from cygnet_build import glosstag as gt
from cygnet_build.cili import read_cili_tsv, write_cili_cyg
from cygnet_build.format import cyg

_STEP3 = Path(__file__).parent.parent / 'cygnet_build' / 'steps' / '03_glosstag_layer.py'
_spec = importlib.util.spec_from_file_location('glosstag_layer', _STEP3)
step3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(step3)


def _wf(form, tag='ignore', senses=None, sep=None, kind='wf'):
    tok = {'form': form, 'kind': [kind] if isinstance(kind, str) else kind, 'tag': tag}
    if senses:
        tok['senses'] = senses
    if sep is not None:
        tok['sep'] = sep
    return tok


def _part(kind, action):
    return {'kind': [kind], 'action': action}


# Three GlossTag lines (own-pt's data/ann/*.jl format).
_DOG = {  # a definition and an example; the example is not CILI's gloss
    'ofs': '02084071', 'type': 'n', 'keys': ['dog%1:05:00::'],
    'text': 'a member of the genus Canis; “the dog barked”',
    'tokens': [
        _part('def', 'open'),
        _wf('a'), _wf('member', 'man', ['member%1:05:00::']), _wf('of'), _wf('the'),
        _wf('genus', 'auto', ['genus%1:14:00::']),
        _wf('Canis', 'man', ['canis%1:05:00::'], sep=''), _wf(';'),
        _part('def', 'close'),
        _part('ex', 'open'),
        _wf('the'), _wf('dog', 'man', ['dog%1:05:00::']), _wf('barked', 'un'),
        _part('ex', 'close')]}
_PITCH = {  # a domain (classif), two expressions (globs), a satellite
    'ofs': '00023655', 'type': 's', 'keys': ['outside%5:00:00:wide:00'],
    'text': '(of a baseball pitch) on the far side of home plate',
    'tokens': [
        _part('classif', 'open'),
        _wf('(', sep=''), _wf('of'), _wf('a'),
        {'kind': ['glob', 'a'], 'glob': 'man', 'tag': 'man', 'senses': ['baseball_pitch%1:04:00::']},
        _wf('baseball', 'un', kind=['cf', 'a']), _wf('pitch', 'un', sep='', kind=['cf', 'a']),
        _wf(')'),
        _part('classif', 'close'),
        _part('def', 'open'),
        _wf('on'), _wf('the'), _wf('far', 'man', ['far%3:00:00::']),
        _wf('side', 'purposefully ignored', ['purposefully_ignored%0:00:00::']), _wf('of'),
        {'kind': ['glob', 'b'], 'glob': 'auto', 'tag': 'auto', 'senses': ['home_plate%1:06:00::']},
        _wf('home', 'un', kind=['cf', 'b']), _wf('plate', 'un', kind=['cf', 'b']),
        _part('def', 'close')]}
_GENUS = {'ofs': '08000000', 'type': 'n', 'keys': ['genus%1:14:00::'],
          'text': 'a taxonomic group', 'tokens': [_part('def', 'open'), _wf('a'),
                                                  _wf('taxonomic', 'un'), _wf('group', 'un'),
                                                  _part('def', 'close')]}

# CILI writes Canis in quotes GlossTag does not have: the offsets must be
# into CILI's text.
_CILI_TSV = ('ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n'
             "i3\t1\t\tpwn-3.0:02084071-n\ta member of the genus `Canis'\n"
             'i10\t1\t\tpwn-3.0:00023655-s\t(of a baseball pitch) on the far side of home plate\n'
             'i61\t1\t\tpwn-3.0:08000000-n\ta taxonomic group\n'
             'i60\t1\t\tpwn-3.0:08000001-n\tone of the persons who compose a social group\n'
             'i70\t1\t\tpwn-3.0:08000002-n\t(baseball) base consisting of a rubber slab\n'
             'i71\t1\t\tpwn-3.0:08000003-n\t(baseball) the act of throwing a baseball\n')


def _write_corpus(path: Path, records, broken: bool = False) -> Path:
    lines = [json.dumps(r, ensure_ascii=False) for r in records]
    if broken:  # the slip of the pinned files: a missing quote
        lines[0] = lines[0].replace('], "tag":', '],tag":', 1).replace(', ', ',')
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


# ---------------------------------------------------------------- Step 2


def test_parse_line_repairs_the_missing_quote():
    assert gt.parse_line('{"kind":["wf"],tag":"man"}') == {'kind': ['wf'], 'tag': 'man'}


def test_pwn_id_keeps_satellites_as_s():
    assert gt.pwn_id(_PITCH) == '00023655-s'
    assert gt.pwn_id({'ofs': '1740', 'type': 'n'}) == '00001740-n'


def _spans(item):
    return [(item['text'][s:e], key) for s, e, key in item['spans']]


def test_extract_leaves_out_examples_and_untagged_words():
    item = gt.extract(_DOG)
    assert item['text'] == 'a member of the genus Canis'
    assert _spans(item) == [('member', 'member%1:05:00::'), ('genus', 'genus%1:14:00::'),
                            ('Canis', 'canis%1:05:00::')]
    assert item['counts'] == {'tagged': 3, 'by hand': 2}


def test_extract_expressions_domains_and_ignored_words():
    item = gt.extract(_PITCH)
    assert item['text'] == '(of a baseball pitch) on the far side of home plate'
    # 'side' is purposefully_ignored: not a tag
    assert _spans(item) == [('baseball pitch', 'baseball_pitch%1:04:00::'),
                            ('far', 'far%3:00:00::'), ('home plate', 'home_plate%1:06:00::')]


def test_extract_keeps_the_first_of_several_senses():
    rec = {'ofs': '1', 'type': 'n', 'keys': [], 'tokens': [
        _part('def', 'open'), _wf('age', 'man', ['age%1:28:00::', 'age%1:28:01::']),
        _part('def', 'close')]}
    item = gt.extract(rec)
    assert item['spans'] == [[0, 3, 'age%1:28:00::']]
    assert item['counts']['several senses'] == 1


def _record(*tokens):
    return {'ofs': '1', 'type': 'n', 'keys': [],
            'tokens': [_part('def', 'open'), *tokens, _part('def', 'close')]}


def test_extract_keeps_one_of_overlapping_expressions():
    """Hand tagging wins; then a word left free keeps its own tag."""
    item = gt.extract(_record(
        {'kind': ['glob', 'a'], 'tag': 'auto', 'senses': ['home_plate%1:06:00::']},
        {'kind': ['glob', 'b'], 'tag': 'man', 'senses': ['plate_umpire%1:18:00::']},
        _wf('home', 'auto', ['home%1:15:00::'], kind=['cf', 'a']),
        _wf('plate', 'un', kind=['cf', 'a', 'b']), _wf('umpire', 'un', kind=['cf', 'b'])))
    assert _spans(item) == [('home', 'home%1:15:00::'), ('plate umpire', 'plate_umpire%1:18:00::')]
    assert item['counts']['overlapping'] == 1


def test_discontinuous_expression_is_one_span_per_part():
    item = gt.extract(_record(
        {'kind': ['glob', 'a'], 'tag': 'man', 'senses': ['look_up%2:31:00::']},
        _wf('look', 'un', kind=['cf', 'a']), _wf('it'), _wf('up', 'un', kind=['cf', 'a'])))
    assert item['spans'] == [[0, 4, 'look_up%2:31:00::'], [8, 10, 'look_up%2:31:00::']]


def test_extract_corpus(tmp_path):
    path = _write_corpus(tmp_path / 'annotation-aa.jl', [_DOG, _PITCH, _GENUS], broken=True)
    glosses, keys, counts = gt.extract_corpus([path])
    assert set(glosses) == {'02084071-n', '00023655-s', '08000000-n'}
    assert glosses['08000000-n'] == {'text': 'a taxonomic group', 'spans': []}
    assert keys == {'dog%1:05:00::': '02084071-n', 'outside%5:00:00:wide:00': '00023655-s',
                    'genus%1:14:00::': '08000000-n'}
    assert counts['synsets'] == 3 and counts['tagged'] == 6
    assert counts['by hand'] == 4 and counts['glosses with a tagged word'] == 2


def test_fetch_checks_the_checksums(tmp_path):
    src = tmp_path / 'src'
    src.mkdir()
    (src / 'annotation-aa.jl').write_text('{}\n')
    digest = hashlib.sha256(b'{}\n').hexdigest()
    sums = tmp_path / 'sums'
    sums.write_text(f'{digest}  annotation-aa.jl\n')
    dest = tmp_path / 'dest'
    assert gt.fetch(dest, src.as_uri() + '/', sums) == 1
    assert (dest / 'annotation-aa.jl').read_text() == '{}\n'
    assert gt.fetch(dest, src.as_uri() + '/', sums) == 0          # already there
    sums.write_text(f'{"0" * 64}  annotation-aa.jl\n')
    with pytest.raises(ValueError, match='checksum'):
        gt.fetch(tmp_path / 'other', src.as_uri() + '/', sums)


def test_the_pinned_manifest_lists_the_corpus():
    files = gt.manifest()
    assert len(files) == 118
    assert all(len(d) == 64 and int(d, 16) >= 0 for d in files.values())
    assert gt.GLOSSTAG_COMMIT in gt.GLOSSTAG_RAW


# ---------------------------------------------------------------- Step 3


@pytest.mark.parametrize('key, sense_id', [
    ('necessary%3:00:00::', 'oewn-necessary__3.00.00..'),
    ('dog%1:05:00::', 'oewn-dog__1.05.00..'),
    ("earth's_surface%1:17:00::", 'oewn-earth-apos-s_surface__1.17.00..'),
    ('reddish-brown%5:00:00:chromatic:00', 'oewn-reddish--brown__5.00.00.chromatic.00'),
    ('new%5:00:00:unaccustomed_to:00', 'oewn-new__5.00.00.unaccustomed-sp-to.00'),
    ('tcp/ip%1:10:00::', 'oewn-tcp-sol-ip__1.10.00..'),
    ('Canis%1:05:00::', 'oewn-canis__1.05.00..'),
])
def test_sense_key_to_oewn_id(key, sense_id):
    assert gt.sense_key_to_oewn_id(key) == sense_id


def _oewn_cyg(path: Path) -> Path:
    """An OEWN .cyg file: member (its key unchanged), genus (renumbered:
    found by ILI and lemma), home plate (renumbered, its synset merged
    into another: not found, though it is the one home plate sense of its
    lexicographer file), baseball pitch; canis is not there.  Its glosses: dog's and member's differ from CILI's, genus's
    is the same but for case and spacing."""
    concepts = [cyg.Concept(f'cili.{i}', 'noun', i) for i in ('i3', 'i60', 'i61', 'i70', 'i71')]
    lexemes = [cyg.Lexeme(f'oewn-{w.replace(" ", "_")}-n', 'en', [cyg.Wordform(w)])
               for w in ('dog', 'member', 'genus', 'home plate', 'baseball pitch')]
    senses = [cyg.Sense('oewn-dog__1.05.00..', 'oewn-dog-n', 'cili.i3'),
              cyg.Sense('oewn-member__1.05.00..', 'oewn-member-n', 'cili.i60'),
              cyg.Sense('oewn-genus__1.14.01..', 'oewn-genus-n', 'cili.i61'),
              cyg.Sense('oewn-home_plate__1.06.01..', 'oewn-home_plate-n', 'cili.i70'),
              cyg.Sense('oewn-baseball_pitch__1.04.00..', 'oewn-baseball_pitch-n', 'cili.i71')]
    glosses = [cyg.Gloss('cili.i3', 'en', 'a domesticated canine'),
               cyg.Gloss('cili.i60', 'en', 'a person who belongs to a group'),
               cyg.Gloss('cili.i61', 'en', 'A taxonomic  group')]
    return cyg.write_cyg(path, cyg.Header('oewn', 'Open English Wordnet', '2025+', 'en'),
                         [*concepts, *lexemes, *senses, *glosses])


@pytest.fixture()
def glosstag_files(tmp_path):
    corpus = _write_corpus(tmp_path / 'annotation-aa.jl', [_DOG, _PITCH, _GENUS])
    glosses, keys, _ = gt.extract_corpus([corpus])
    (tmp_path / 'cili.tsv').write_text(_CILI_TSV, encoding='utf-8')
    return {'glosses': glosses, 'keys': keys}, tmp_path / 'cili.tsv', _oewn_cyg(
        tmp_path / 'oewn-2025+.cyg')


def _ili_of(tsv):
    return {row.original_id: row.ili for row in read_cili_tsv(tsv)}


def test_resolve_by_key_and_by_ili_and_lemma(glosstag_files):
    data, tsv, oewn_path = glosstag_files
    oewn = gt.OewnSenses.from_cyg(oewn_path)
    ili_of = _ili_of(tsv)
    r = oewn.resolve('member%1:05:00::', data['keys'], ili_of)
    assert (r.sense, r.how) == ('oewn-member__1.05.00..', 'sense key')
    r = oewn.resolve('genus%1:14:00::', data['keys'], ili_of)
    assert (r.sense, r.how) == ('oewn-genus__1.14.01..', 'ILI and lemma')
    # No guess by lemma and lexicographer file, though OEWN has one
    # home plate sense in noun.artifact
    r = oewn.resolve('home_plate%1:06:00::', data['keys'], ili_of)
    assert (r.sense, r.how) == (None, 'not a PWN 3.0 sense key')
    r = oewn.resolve('canis%1:05:00::', data['keys'], ili_of)
    assert (r.sense, r.how) == (None, 'not a PWN 3.0 sense key')
    # The key's synset is known, its ILI too, but OEWN has no such concept
    r = oewn.resolve('cat%1:05:00::', {'cat%1:05:00::': '00023655-s'}, ili_of)
    assert (r.sense, r.how) == (None, 'ILI not in OEWN')


def _write_layer(glosstag_files, out):
    data, tsv, oewn_path = glosstag_files
    return gt.write_glosstag_cyg(data['glosses'], data['keys'], _ili_of(tsv),
                                 gt.OewnSenses.from_cyg(oewn_path), out)


def test_write_glosstag_cyg(glosstag_files, tmp_path):
    stats, unresolved = _write_layer(glosstag_files, tmp_path / 'glosstag.cyg')
    assert cyg.validate(tmp_path / 'glosstag.cyg') == []
    header, records = cyg.read_cyg(tmp_path / 'glosstag.cyg')
    assert (header.id, header.language) == ('glosstag', 'en') and header.licence_url
    glosses = {g.definiendum: g for g in records}
    assert set(glosses) == {'cili.i3', 'cili.i10', 'cili.i61'}
    dog = glosses['cili.i3']
    assert dog.text == 'a member of the genus Canis'
    assert [(dog.text[s:e], sid) for s, e, sid in dog.annotations] == [
        ('member', 'oewn-member__1.05.00..'), ('genus', 'oewn-genus__1.14.01..')]
    assert dog.provenance == [cyg.Provenance('glosstag', gt.GLOSSTAG_VERSION, '02084071-n')]
    assert [sid for _s, _e, sid in glosses['cili.i10'].annotations] == [
        'oewn-baseball_pitch__1.04.00..']
    assert unresolved == {'canis%1:05:00::\tnot a PWN 3.0 sense key': 1,
                          'far%3:00:00::\tnot a PWN 3.0 sense key': 1,
                          'home_plate%1:06:00::\tnot a PWN 3.0 sense key': 1}
    assert stats['tokens'] == 3 and stats['glosses with a tagged word'] == 2


def test_find_oewn_takes_the_planned_file(tmp_path):
    _oewn_cyg(tmp_path / 'oewn-2025+.cyg')
    _oewn_cyg(tmp_path / 'oewn-2024.cyg')
    (tmp_path / 'manifest.txt').write_text('oewn-2025+.cyg\n')
    assert step3.find_oewn(tmp_path).name == 'oewn-2025+.cyg'


def _open_db(db_dir):
    conn = sqlite3.connect(str(db_dir / 'c.db'))
    conn.execute(f"ATTACH '{db_dir / 'p.db'}' AS p")
    return conn


def _merged(glosstag_files, tmp_path, order):
    """Merge CILI, the GlossTag layer and OEWN in *order*."""
    _data, tsv, oewn_path = glosstag_files
    write_cili_cyg(tsv, tmp_path / 'cili.cyg')
    _write_layer(glosstag_files, tmp_path / 'glosstag.cyg')
    files = {'cili': tmp_path / 'cili.cyg', 'glosstag': tmp_path / 'glosstag.cyg',
             'oewn': oewn_path}
    db_dir = tmp_path / 'db'
    db_dir.mkdir()
    build_test_db(db_dir / 'c.db', db_dir / 'p.db', [files[f] for f in order])
    return _open_db(db_dir)


_SOURCES = """SELECT pr.code FROM p.provenance pv
    JOIN p.prov_tables pt ON pt.rowid = pv.table_rowid AND pt.name = 'glosses'
    JOIN p.prov_resources pr ON pr.rowid = pv.resource_rowid
    WHERE pv.item_rowid = ?"""


def _english_glosses(conn):
    """{ili: (gloss, [its sources])}; there is one per concept."""
    out = {}
    for rowid, ili, text in conn.execute(
            "SELECT g.rowid, c.ili, g.gloss FROM glosses g "
            "JOIN concepts c ON c.rowid = g.concept_rowid "
            "JOIN languages l ON l.rowid = g.language_rowid AND l.code = 'en'"):
        assert ili not in out, f'{ili} has two English glosses'
        out[ili] = (text, sorted(code for (code,) in conn.execute(_SOURCES, (rowid,))))
    return out


@pytest.mark.parametrize('order', [('cili', 'glosstag', 'oewn'), ('cili', 'oewn', 'glosstag')])
def test_glosstag_gloss_is_kept_first_then_cilis_then_oewns(glosstag_files, tmp_path, order):
    """A concept's English gloss is GlossTag's, then CILI's, then OEWN's,
    whatever the order the files are merged in.  One that loses is the
    kept one's provenance, whatever its text."""
    glosses = _english_glosses(_merged(glosstag_files, tmp_path, order))
    # CILI's `Canis' and OEWN's own gloss differ from GlossTag's: their
    # provenance joins all the same (CILI's is PWN 3.0's)
    assert glosses['i3'] == ('a member of the genus Canis', ['glosstag', 'oewn', 'pwn'])
    # CILI's text is the same: its provenance (PWN 3.0) joins
    assert glosses['i10'] == ('(of a baseball pitch) on the far side of home plate',
                              ['glosstag', 'pwn'])
    # OEWN's text is the same as both
    assert glosses['i61'] == ('a taxonomic group', ['glosstag', 'oewn', 'pwn'])
    # No GlossTag gloss: CILI's is kept before OEWN's, which differs
    assert glosses['i60'] == ('one of the persons who compose a social group',
                              ['oewn', 'pwn'])


@pytest.mark.parametrize('translation_first', [True, False])
def test_a_losing_machine_translation_of_another_text_is_dropped(tmp_path, translation_first):
    """A machine translation that loses to a better English gloss is not
    the kept gloss's provenance unless its text is the same: it is no
    source's own gloss of the concept.  Whichever is merged first."""
    concept = cyg.Concept('cili.i3', 'noun', 'i3')
    oewn = cyg.write_cyg(tmp_path / 'oewn.cyg', cyg.Header('oewn', 'OEWN', '2025', 'en'), [
        concept, cyg.Gloss('cili.i3', 'en', 'a domesticated canine'),
        cyg.Concept('cili.i4', 'noun', 'i4'), cyg.Gloss('cili.i4', 'en', 'a pet that barks')])
    mtg = cyg.write_cyg(tmp_path / 'mtg.cyg', cyg.Header('mtg', 'MT', 'm', 'en'), [
        concept, cyg.Gloss('cili.i3', 'en', 'a barking pet', translated_from='fi',
                           provenance=[cyg.Provenance('mtg', 'm')], source_text='haukkuva'),
        cyg.Concept('cili.i4', 'noun', 'i4'),
        cyg.Gloss('cili.i4', 'en', 'A pet that  barks', translated_from='fi',
                  provenance=[cyg.Provenance('mtg', 'm')], source_text='haukku')])
    db_dir = tmp_path / 'db'
    db_dir.mkdir()
    build_test_db(db_dir / 'c.db', db_dir / 'p.db', [mtg, oewn] if translation_first else [oewn, mtg])
    glosses = _english_glosses(_open_db(db_dir))
    assert glosses['i3'] == ('a domesticated canine', ['oewn'])
    # The same text but for case and spacing: the translation's provenance joins
    assert glosses['i4'] == ('a pet that barks', ['mtg', 'oewn'])


def test_cilis_gloss_is_kept_before_oewns_merged_first(tmp_path):
    """The rank is the resource's, not the merge order's.  The OEWN gloss
    it replaces, though of another text, leaves its provenance to it."""
    tsv = tmp_path / 'cili.tsv'
    tsv.write_text(_CILI_TSV, encoding='utf-8')
    write_cili_cyg(tsv, tmp_path / 'cili.cyg')
    oewn = _oewn_cyg(tmp_path / 'oewn-2025+.cyg')
    db_dir = tmp_path / 'db'
    db_dir.mkdir()
    build_test_db(db_dir / 'c.db', db_dir / 'p.db', [oewn, tmp_path / 'cili.cyg'])
    glosses = _english_glosses(_open_db(db_dir))
    assert glosses['i3'] == ("a member of the genus `Canis'", ['oewn', 'pwn'])
    assert glosses['i61'] == ('a taxonomic group', ['oewn', 'pwn'])


@pytest.mark.parametrize('order', [('cili', 'glosstag', 'oewn'), ('cili', 'oewn', 'glosstag')])
def test_merged_glosstag_gloss_points_at_oewn_senses(glosstag_files, tmp_path, order):
    """End to end: the annotations of the kept GlossTag gloss are in
    gloss_annotations, naming the right OEWN senses at offsets into the
    stored text."""
    conn = _merged(glosstag_files, tmp_path, order)
    rows = conn.execute(
        "SELECT g.gloss, a.start_offset, a.end_offset, pv.original_id, c.ili "
        "FROM gloss_annotations a "
        "JOIN glosses g ON g.rowid = a.gloss_rowid "
        "JOIN senses s ON s.rowid = a.sense_rowid "
        "JOIN concepts c ON c.rowid = s.concept_rowid "
        "JOIN p.provenance pv ON pv.item_rowid = s.rowid "
        "JOIN p.prov_tables pt ON pt.rowid = pv.table_rowid AND pt.name = 'senses' "
        "ORDER BY g.gloss DESC, a.start_offset").fetchall()
    assert [(text[s:e], sid, ili) for text, s, e, sid, ili in rows] == [
        ('member', 'oewn-member__1.05.00..', 'i60'),
        ('genus', 'oewn-genus__1.14.01..', 'i61'),
        ('baseball pitch', 'oewn-baseball_pitch__1.04.00..', 'i71')]


def test_annotations_go_into_cili_cyg(tmp_path):
    """write_cili_cyg() can still write annotated glosses (AnnotatedSentences
    naming senses of another file); a span outside its gloss is left out."""
    tsv = tmp_path / 'cili.tsv'
    tsv.write_text('ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n'
                   'i3\t1\t\tpwn-3.0:02084071-n\ta member of the genus Canis\n'
                   'i4\t1\t\tpwn-3.0:00000001-v\tto go\n', encoding='utf-8')
    out = tmp_path / 'cili.cyg'
    counts = write_cili_cyg(tsv, out, {'i3': [[14, 19, 'oewn-genus__1.14.00..'],
                                              [20, 99, 'oewn-x__1.00.00..']]})
    assert counts == {'concepts': 2, 'glosses': 2, 'annotations': 1, 'annotations dropped': 1}
    assert cyg.validate(out) == []
    gloss = next(r for r in cyg.read_cyg(out)[1] if isinstance(r, cyg.Gloss))
    assert gloss.annotations == [(14, 19, 'oewn-genus__1.14.00..')]
