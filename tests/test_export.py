"""Tests for cygnet_build/export.py and cygnet_build/steps/09_export.py:
the merged .cyg and WN-LMF exports of the merged database."""

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from conftest import build_test_db
from lxml import etree

from cygnet_build.export import DTD_PATH, CygExporter, LmfExporter, lmf_pos, lmf_rel_type, source_tokens, validate_dtd
from cygnet_build.format import cyg
from cygnet_build.lmf import DC_NS

_ROOT = Path(__file__).parent.parent
_WORDNETS_DIR = Path(__file__).parent / 'wordnets'
_DTD = DTD_PATH
DC = f'{{{DC_NS}}}'


def _load_script():
    spec = importlib.util.spec_from_file_location(
        'validate_and_export', _ROOT / 'cygnet_build' / 'steps' / '09_export.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope='module')
def exported(tmp_path_factory):
    """wn-en + wn-fr + lmf-xx merged, then exported with and without
    provenance; returns (full path, small path, cygnet.db connection)."""
    build_dir = tmp_path_factory.mktemp('export_build')
    db_path, prov_path = build_dir / 'cygnet.db', build_dir / 'provenance.db'
    build_test_db(db_path, prov_path, _INPUTS)
    conn = sqlite3.connect(str(db_path))
    full, small = build_dir / 'cygnet.xml', build_dir / 'cygnet_small.xml'
    LmfExporter(conn, prov_path).write(full, small)
    return full, small, conn


_INPUTS = [_WORDNETS_DIR / 'wn-en.cyg', _WORDNETS_DIR / 'wn-fr.cyg', _WORDNETS_DIR / 'lmf-xx.xml']


@pytest.fixture(scope='module')
def merged_cyg(tmp_path_factory):
    """The same merge exported as one .cyg file; returns (path, counts,
    cygnet.db connection)."""
    build_dir = tmp_path_factory.mktemp('export_cyg')
    db_path, prov_path = build_dir / 'cygnet.db', build_dir / 'provenance.db'
    build_test_db(db_path, prov_path, _INPUTS)
    out = build_dir / 'cygnet.cyg'
    counts = CygExporter(sqlite3.connect(str(db_path)), prov_path).write(out)
    return out, counts, sqlite3.connect(str(db_path))


def _tree(path: Path):
    return etree.parse(str(path), etree.XMLParser(load_dtd=False, no_network=True,
                                                  resolve_entities=False))


class TestStructure:
    def test_concepts_lexicon_and_one_lexicon_per_language(self, exported):
        full, _small, _conn = exported
        lexicons = _tree(full).getroot().findall('Lexicon')
        ids = [lx.get('id') for lx in lexicons]
        assert ids[0] == 'cygnet' and lexicons[0].get('language') == 'mul'
        assert set(ids[1:]) == {'cygnet-en', 'cygnet-fr', 'cygnet-fi'}
        for lx in lexicons[1:]:
            assert lx.find('Requires').get('ref') == 'cygnet'

    def test_concepts_carry_definitions_and_forward_relations(self, exported):
        full, _small, conn = exported
        root = _tree(full).getroot()
        concepts = root.find('Lexicon[@id="cygnet"]')
        dog_rowid = conn.execute("SELECT rowid FROM concepts WHERE ili = 'i3'").fetchone()[0]
        dog = concepts.find(f'Synset[@id="cygnet-{dog_rowid}"]')
        assert dog.get('ili') == 'i3' and dog.get(f'{DC}identifier') == 'cili.i3'
        langs = {d.get('language') for d in dog.findall('Definition')}
        assert {'en', 'fi'} <= langs   # wn-fr's gloss copies the English one and is dropped
        rels = [(r.get('relType'), r.get('target')) for r in dog.findall('SynsetRelation')]
        animal_rowid = conn.execute("SELECT rowid FROM concepts WHERE ili = 'i2'").fetchone()[0]
        assert ('hypernym', f'cygnet-{animal_rowid}') in rels
        animal = concepts.find(f'Synset[@id="cygnet-{animal_rowid}"]')
        assert all(r.get('relType') != 'hyponym' for r in animal.findall('SynsetRelation'))

    def test_relation_without_an_lmf_name_becomes_other_with_dc_type(self, exported):
        full, _small, conn = exported
        rowids = [r for (r,) in conn.execute('SELECT rowid FROM concepts ORDER BY rowid LIMIT 2')]
        type_rowid = conn.execute("SELECT rowid FROM relation_types WHERE type = 'hyponym_of'").fetchone()[0]
        conn.execute('INSERT INTO concept_relations (source_rowid, target_rowid, type_rowid) VALUES (?, ?, ?)',
                     (rowids[0], rowids[1], type_rowid))
        try:
            out = full.with_name('other.xml')
            LmfExporter(conn).write(out, full.with_name('other_small.xml'))
        finally:
            conn.rollback()
        others = [r for r in _tree(out).getroot().iter('SynsetRelation') if r.get('relType') == 'other']
        assert [r.get(f'{DC}type') for r in others] == ['hyponym_of']

    def test_relation_types_come_from_the_registry(self):
        assert lmf_rel_type('concept', 'class_hyponym_of') == 'hypernym'
        assert lmf_rel_type('concept', 'part_meronym_of') == 'holo_part'
        assert lmf_rel_type('sense', 'antonym') == 'antonym'
        assert lmf_rel_type('sense', 'specialisation_of') == 'specialisation_of'
        assert (lmf_pos('noun'), lmf_pos('adj'), lmf_pos('num'), lmf_pos(None)) == ('n', 'a', 'x', 'u')

    def test_meronymy_written_as_stored(self, exported):
        """lmf-xx has 'cat holo_part animal': stored as 'cat
        part_meronym_of animal', written back as it came."""
        full, _small, conn = exported
        cat = conn.execute("SELECT rowid FROM concepts WHERE ili = 'i10'").fetchone()[0]
        animal = conn.execute("SELECT rowid FROM concepts WHERE ili = 'i2'").fetchone()[0]
        concepts = _tree(full).getroot().find('Lexicon[@id="cygnet"]')
        rels = [(r.get('relType'), r.get('target'))
                for r in concepts.find(f'Synset[@id="cygnet-{cat}"]').findall('SynsetRelation')]
        assert ('holo_part', f'cygnet-{animal}') in rels

    def test_entries_senses_and_examples_with_offsets(self, exported):
        full, _small, _conn = exported
        root = _tree(full).getroot()
        xx = root.find('Lexicon[@id="cygnet-fi"]')
        koira = next(e for e in xx.iter('LexicalEntry') if e.find('Lemma').get('writtenForm') == 'koira')
        assert koira.find('Lemma').get('partOfSpeech') == 'n'
        assert [f.get('writtenForm') for f in koira.findall('Form')] == ['koirat']
        assert koira.find('Lemma/Pronunciation').text == 'ˈkoi̯rɑ'
        sense = koira.find('Sense')
        assert sense.get('synset').startswith('cygnet-fi-')
        # the Cygnet indexes, in dc:identifier (WN-LMF ids must be XML names)
        dc = '{https://globalwordnet.github.io/schemas/dc/}identifier'
        assert koira.get(dc).startswith('fi:koira~')
        assert sense.get(dc) == f'{koira.get(dc)}::cili.i3'
        examples = {e.text: e.get('note') for e in sense.findall('Example')}
        assert examples['Koira haukkuu.'] == 'offsets=0,5'
        assert 'Se on eläin.' not in examples  # the sense's word is not in it
        # the language lexicon has a Synset for each concept it lexicalises, with its own definition
        synset = xx.find(f'Synset[@id="{sense.get("synset")}"]')
        assert synset.get('ili') == 'i3'
        assert [d.text for d in synset.findall('Definition')] == ['kotieläin, joka haukkuu']

    def test_symmetric_sense_relation_written_once(self, exported):
        full, _small, _conn = exported
        root = _tree(full).getroot()
        antonyms = [r for r in root.iter('SenseRelation') if r.get('relType') == 'antonym']
        assert len(antonyms) == 2   # gleaming/glowing (en) and koira/kissa (fi)


class TestProvenance:
    def test_source_tokens(self):
        assert source_tokens([('oewn', '2025+', 'oewn-dog-n'), ('plwn', '5.0', None)]) == \
            'oewn:2025+:oewn-dog-n plwn:5.0'

    def test_full_variant_has_sources_small_has_none(self, exported):
        full, small, _conn = exported
        full_root, small_root = _tree(full).getroot(), _tree(small).getroot()
        dog = next(s for s in full_root.find('Lexicon[@id="cygnet"]').iter('Synset') if s.get('ili') == 'i3')
        assert 'wn-en:1.0:oewn-dog-n' in dog.get(f'{DC}source')
        assert not any(e.get(f'{DC}source') for e in small_root.iter())


class TestValidity:
    def test_both_variants_validate_against_the_dtd(self, exported):
        full, small, _conn = exported
        assert validate_dtd(full, _DTD) == []
        assert validate_dtd(small, _DTD) == []

    def test_script_validate_agrees(self, exported):
        full, _small, _conn = exported
        assert _load_script().validate(full)

    def test_wn_loads_and_adds_the_export(self, exported, tmp_path):
        """The export is a usable wn resource: the concepts lexicon and the
        language lexicons that Require it all install."""
        import wn
        import wn.lmf
        _full, small, _conn = exported
        resource = wn.lmf.load(str(small), progress_handler=None)
        ids = [lx['id'] for lx in resource['lexicons']]
        assert ids[0] == 'cygnet' and 'cygnet-fi' in ids
        wn.config.data_directory = str(tmp_path / 'wn')
        wn.add(str(small), progress_handler=None)
        installed = {lx.id for lx in wn.lexicons()}
        assert {'cygnet', 'cygnet-en', 'cygnet-fr', 'cygnet-fi'} <= installed
        assert wn.Wordnet(lexicon='cygnet-fi').synsets('koira')


class TestMergedCyg:
    def test_valid_against_the_xsd(self, merged_cyg):
        out, _counts, _conn = merged_cyg
        assert cyg.validate(out) == []

    def test_every_item_is_written_once(self, merged_cyg):
        out, counts, conn = merged_cyg
        tables = {'ConceptLayer': 'concepts', 'LexemeLayer': 'lexemes', 'SenseLayer': 'senses',
                  'GlossLayer': 'glosses', 'ConceptRelationLayer': 'concept_relations',
                  'SenseRelationLayer': 'sense_relations', 'ExampleLayer': 'examples'}
        for layer, table in tables.items():
            assert counts[layer] == conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], layer
        header, records = cyg.read_cyg(out)
        assert (header.id, header.language, header.licence) == ('cygnet', 'mul', 'CC BY 4.0')

    def test_concepts_relations_and_provenance(self, merged_cyg):
        out, _counts, _conn = merged_cyg
        _header, records = cyg.read_cyg(out)
        dog = next(r for r in records if isinstance(r, cyg.Concept) and r.ili == 'i3')
        assert dog.id == 'cili.i3' and dog.cls == 'noun'
        assert cyg.Provenance('wn-en', '1.0', 'oewn-dog-n') in dog.provenance
        rels = [r for r in records if isinstance(r, cyg.Relation)]
        assert any(r.relation_type == 'class_hyponym_of' and (r.source, r.target) == ('cili.i3', 'cili.i2')
                   for r in rels)
        assert not any(r.source == 'cili.i2' and r.target == 'cili.i3' for r in rels)

    def test_glosses_examples_and_annotations(self, merged_cyg):
        out, _counts, _conn = merged_cyg
        _header, records = cyg.read_cyg(out)
        lexemes = {r.id: r for r in records if isinstance(r, cyg.Lexeme)}
        senses = {r.id: r for r in records if isinstance(r, cyg.Sense)}
        koira = next(x for x in lexemes.values() if x.wordforms[0].form == 'koira')
        assert koira.language == 'fi' and [w.form for w in koira.wordforms] == ['koira', 'koirat']
        assert koira.wordforms[0].pronunciations[0].text == 'ˈkoi̯rɑ'
        sense = next(s for s in senses.values() if s.signifier == koira.id)
        assert sense.id == f'{koira.id}::cili.i3'   # the sense's index
        example = next(r for r in records if isinstance(r, cyg.Example) and r.text == 'Koira haukkuu.')
        assert example.annotations == [(0, 5, sense.id)]
        glosses = [r for r in records if isinstance(r, cyg.Gloss) and r.definiendum == 'cili.i3']
        assert 'kotieläin, joka haukkuu' in [g.text for g in glosses]

    def test_symmetric_relations_from_the_lower_id(self, tmp_path):
        """A symmetric relation is written from the lower of its two ids
        (docs/CYG_FORMAT.md), not from the lower rowid as the database
        stores it: cili.i7 similar cili.i6 is written cili.i6 -> cili.i7."""
        db_path, prov_path = tmp_path / 'cygnet.db', tmp_path / 'provenance.db'
        build_test_db(db_path, prov_path, [_WORDNETS_DIR / 'wn-en.cyg'])
        conn = sqlite3.connect(str(db_path))
        rowid = dict(conn.execute('SELECT ili, rowid FROM concepts'))
        changed = conn.execute(
            'UPDATE concept_relations SET source_rowid = ?, target_rowid = ? '
            'WHERE source_rowid = ? AND target_rowid = ?',
            (rowid['i7'], rowid['i6'], rowid['i6'], rowid['i7'])).rowcount
        assert changed == 1
        CygExporter(conn, prov_path).write(tmp_path / 'c.cyg')
        _header, records = cyg.read_cyg(tmp_path / 'c.cyg')
        similar = [(r.source, r.target) for r in records
                   if isinstance(r, cyg.Relation) and r.relation_type == 'similar']
        assert ('cili.i6', 'cili.i7') in similar
        assert all(source < target for source, target in similar)

    def test_script_writes_and_validates_both(self, tmp_path):
        db_path, prov_path = tmp_path / 'cygnet.db', tmp_path / 'provenance.db'
        build_test_db(db_path, prov_path, [_WORDNETS_DIR / 'wn-en.cyg'])
        script = _load_script()
        assert script.export_cyg(db_path, prov_path, tmp_path / 'cygnet.cyg')
        assert script.export_lmf(db_path, None, tmp_path)
        assert (tmp_path / 'cygnet_small.xml').exists()
