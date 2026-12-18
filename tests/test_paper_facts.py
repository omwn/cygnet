"""Tests for paper/paper_facts.py — figures the paper cites, as LaTeX macros."""

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

from cygnet_build.format import cyg
from cygnet_build.merge import PROV_SCHEMA, SCHEMA
from cygnet_build.wordnets import WordnetSource

_PATH = Path(__file__).parent.parent / "paper" / "paper_facts.py"
_spec = importlib.util.spec_from_file_location("paper_facts", _PATH)
_mod = importlib.util.module_from_spec(_spec)
sys.modules["paper_facts"] = _mod
_spec.loader.exec_module(_mod)

baseline_facts = _mod.baseline_facts
build_facts = _mod.build_facts
converted_facts = _mod.converted_facts
render_tex = _mod.render_tex


def _seed_db(path: Path) -> None:
    """Two languages plus 'mul'; CILI, three wordnets and a kinship release."""
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for rowid, code in enumerate(["en", "ja", "mul"], 1):
        con.execute("INSERT INTO languages (rowid, code) VALUES (?, ?)", (rowid, code))
    for code in ["cili", "oewn", "wnja", "tufs-ja",
                 "omw-kin", "omw-kin-en", "omw-kin-ja"]:
        con.execute("INSERT INTO resources (code, version) VALUES (?, '0.1')",
                    (code,))
    for rowid, lang in enumerate([1, 2, 3], 1):
        con.execute(
            "INSERT INTO lexemes (rowid, id, language_rowid) VALUES (?1, 'x' || ?1, ?2)",
            (rowid, lang),
        )
    con.commit()
    con.close()


def _write_examples(path: Path, n: int) -> None:
    """A .cyg file with *n* examples (of a sense: there are no others)."""
    records: list = [cyg.Concept("cili.i1", "noun", "i1"),
                     cyg.Lexeme("x", "en", [cyg.Wordform("x")]),
                     cyg.Sense("x-1", "x", "cili.i1")]
    records += [cyg.Example(f"x {k}", annotations=[(0, 1, "x-1")]) for k in range(n)]
    cyg.write_cyg(path, cyg.Header(path.stem, path.stem, "1.0", "en"), records)


def _seed_build(tmp_path: Path) -> dict:
    """A minimal build tree: DB, .cyg files with a manifest, conflicts, toml."""
    db = tmp_path / "cygnet.db"
    _seed_db(db)
    cyg_dir = tmp_path / "cyg"
    cyg_dir.mkdir()
    presynth = tmp_path / "cygnets_presynth"
    presynth.mkdir()
    (cyg_dir / "manifest.txt").write_text("a-1.0.cyg\nb-1.0.cyg\nc-1.0.cyg\n")
    # (name, examples in the .cyg file, discarded by Step 1 or None for no log)
    for name, kept, discarded in [("a-1.0", 3, 5), ("b-1.0", 2, None), ("c-1.0", 0, 7),
                                  ("stale-1.0", 0, 100)]:
        _write_examples(cyg_dir / f"{name}.cyg", kept)
        if discarded is not None:
            log = {"cyg": {"examples": {"in_source": kept + discarded, "kept": kept,
                                        "discarded": discarded}}}
            (presynth / f"{name}_log.json").write_text(json.dumps(log))
    conflicts = tmp_path / "conflicts.json"
    conflicts.write_text(json.dumps({
        "reversed_relations": [{"resource_id": "x"}, {"resource_id": "x"},
                               {"resource_id": "y"}],
        "cycles": [{"xml_stem": "z-1.0"}],
        "transitive": [{"resource_id": "x", "within_resource": True},
                       {"resource_id": "y", "within_resource": False},
                       {"resource_id": "y", "within_resource": False}],
    }))
    toml = tmp_path / "wordnets.toml"
    toml.write_text(
        'el = ["https://github.com/igamasniak/omw-converters/G.xml.xz"]\n'
        'ja = ["https://github.com/bond-lab/wnja/wnja-2.1.tar.xz"]\n'
        '# old = ["https://github.com/igamasniak/omw-converters/commented-out.xml"]\n'
        'mul = ["https://github.com/omwn/omw-kinship/omw-kin-0.1.tar.xz"]\n'
    )
    raw = tmp_path / "raw"
    raw.mkdir()
    for name in ["G.xml.xz", "wnja-2.1.xml",
                 "omw-kin-0.1.xml", "omw-kin-en-0.1.xml", "omw-kin-ja-0.1.xml",
                 "omw-kin-zu-0.1.xml", "omw-kin-zu-0.0.xml"]:
        (raw / name).write_text("")
    return {"db": db, "cyg_dir": cyg_dir, "conflicts": conflicts, "toml": toml,
            "raw_wns": raw}


def test_coverage_counts_languages_and_wordnets(tmp_path):
    facts = build_facts(**_seed_build(tmp_path))
    cygnet = facts["cygnet"]
    assert cygnet["languages"] == 2       # 'mul' is not a language
    assert cygnet["wordnets"] == 4        # oewn, wnja, tufs-ja, and omw-kin once
    assert cygnet["tufs"] == 1
    assert cygnet["lexicons"] == 6        # every resource but cili


def test_only_the_builds_non_wordnets_are_left_out():
    """The paper leaves out what the build does (CILI, GlossTag, the
    machine-translated glosses), and no longer a 'pwn' row: there is no
    PWN resource."""
    from cygnet_build.merge import NOT_WORDNETS
    assert _mod.NOT_WORDNETS == set(NOT_WORDNETS)
    assert "pwn" not in _mod.NOT_WORDNETS


def test_examples_use_only_planned_files(tmp_path):
    """Excluded: the examples Step 1 discarded (its logs); included: those
    it kept.  Only the .cyg files of the manifest count (not stale-1.0.cyg);
    one with no log (a .cyg source) discarded nothing."""
    facts = build_facts(**_seed_build(tmp_path))
    assert facts["examples"] == {"excluded": 12, "included": 5, "wordnets": 2}


def test_size_keys_keep_the_papers_names(tmp_path):
    """The table sizes are cygnet.synsets, cygnet.entries and
    cygnet.definitions, as the paper cites them, counted from schema 2's
    concepts, lexemes and glosses."""
    facts = build_facts(**_seed_build(tmp_path))
    assert {k: facts["cygnet"][k] for k in
            ("synsets", "senses", "entries", "definitions", "examples")} == {
        "synsets": 0, "senses": 0, "entries": 3, "definitions": 0, "examples": 0}
    tex = render_tex(facts)
    assert r"\csname fact@cygnet.entries\endcsname{3}" in tex
    assert "fact@cygnet.lexemes" not in tex and "fact@cygnet.concepts" not in tex


def test_schema_1_baseline_is_read_under_its_own_table_names(tmp_path):
    """An earlier release (schema 1: synsets, entries, definitions) is
    measured as this build is."""
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE languages (code TEXT);
        CREATE TABLE resources (code TEXT, version TEXT);
        CREATE TABLE synsets (pos TEXT);
        CREATE TABLE entries (language_rowid INTEGER, pos TEXT);
        CREATE TABLE senses (entry_rowid INTEGER);
        CREATE TABLE definitions (definition TEXT);
        CREATE TABLE examples (example TEXT);
        INSERT INTO languages VALUES ('en'), ('mul');
        INSERT INTO resources VALUES ('cili', '1'), ('oewn', '1');
        INSERT INTO synsets VALUES ('n'), ('v');
        INSERT INTO entries VALUES (1, 'n'), (1, 'v'), (2, 'n');
        INSERT INTO senses VALUES (1);
        INSERT INTO definitions VALUES ('a'), ('b'), ('c');
    """)
    con.commit()
    con.close()
    facts = baseline_facts(db, ())
    assert facts == {"languages": 1, "wordnets": 1, "tufs": 0, "lexicons": 1,
                     "synsets": 2, "senses": 1, "entries": 3, "definitions": 3,
                     "examples": 0}


def test_relations_count_rows_and_resources(tmp_path):
    facts = build_facts(**_seed_build(tmp_path))
    assert facts["relations"] == {"reversed": 3, "reversed-wordnets": 2,
                                  "loops": 1, "loop-wordnets": 1, "transitive": 3,
                                  "transitive-within": 1, "transitive-across": 2}


def test_converted_counts_converter_urls_plus_kenet():
    sources = [WordnetSource("https://github.com/igamasniak/omw-converters/x.xml.xz"),
               WordnetSource("https://github.com/igamasniak/omw-converters/y.xml.xz"),
               WordnetSource("https://example.org/z.xml")]
    assert converted_facts(sources) == {"wordnets": 3}


def test_converted_ignores_commented_urls(tmp_path):
    facts = build_facts(**_seed_build(tmp_path))
    assert facts["converted"] == {"wordnets": 2}   # one converter URL + KeNet


def test_tex_has_separators_and_fallback():
    tex = render_tex({"cygnet": {"senses": 3694232}, "x": {"ratio": 0.5}})
    assert r"\expandafter\def\csname fact@cygnet.senses\endcsname{3,694,232}" in tex
    assert r"\csname fact@x.ratio\endcsname{0.5}" in tex
    assert r"\providecommand{\fact}" in tex


def test_multilingual_counts_languages_of_built_version(tmp_path):
    """Three language files of version 0.1 (not the concepts file or 0.0); two kept."""
    facts = build_facts(**_seed_build(tmp_path))
    assert facts["multilingual"] == {"omw-kin": {"languages": 3, "kept": 2}}


def test_baseline_measured_like_current(tmp_path):
    paths = _seed_build(tmp_path)
    assert baseline_facts(paths["db"], ("omw-kin",)) == build_facts(**paths)["cygnet"]


def test_wordnets_include_failed_downloads(tmp_path):
    """A wordnets.toml URL with no download still counts as a wordnet."""
    paths = _seed_build(tmp_path)
    with paths["toml"].open("a") as f:
        f.write('ga = ["http://irishwn.teanga.io/downloads/gfong-0.1.xml.gz"]\n')
    assert build_facts(**paths)["cygnet"]["wordnets"] == 5   # 4 built + gfong


def test_languages_include_failed_downloads(tmp_path):
    """A failed download's language counts, but not twice if already present."""
    paths = _seed_build(tmp_path)
    with paths["toml"].open("a") as f:
        f.write('ga = ["http://irishwn.teanga.io/downloads/gfong-0.1.xml.gz"]\n'
                'en = ["https://example.org/lost-en-1.0.xml"]\n')
    assert build_facts(**paths)["cygnet"]["languages"] == 3   # en, ja + ga


def _seed_dannet(tmp_path: Path) -> tuple[Path, Path]:
    """cygnet.db and provenance.db with omw-da, TUFS Arabic and unreleased dn.

    Lexemes: 1 Arabic (arb), 2 Arabic (ar), 3 Danish from omw-da and dn,
    4 Danish from dn alone.  Concept 1 is from both Danish wordnets, 2 from dn.
    """
    db, prov = tmp_path / "cygnet.db", tmp_path / "provenance.db"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    for rowid, code in enumerate(["arb", "ar", "da"], 1):
        con.execute("INSERT INTO languages (rowid, code) VALUES (?, ?)", (rowid, code))
    for code in ["cili", "omw-arb", "tufs-ar", "omw-da", "dn"]:
        con.execute("INSERT INTO resources (code, version) VALUES (?, '1')", (code,))
    for rowid, lang in [(1, 1), (2, 2), (3, 3), (4, 3)]:
        con.execute("INSERT INTO lexemes (rowid, id, language_rowid) VALUES (?1, 'x' || ?1, ?2)", (rowid, lang))
    for rowid in [1, 2]:
        con.execute("INSERT INTO concepts (rowid, id, class) VALUES (?, ?, 'noun')", (rowid, f"c{rowid}"))
    con.commit()
    con.close()

    con = sqlite3.connect(prov)
    con.executescript(PROV_SCHEMA)
    con.executemany("INSERT INTO prov_resources (rowid, code) VALUES (?, ?)",
                    [(1, "omw-arb"), (2, "tufs-ar"), (3, "omw-da"), (4, "dn")])
    con.executemany("INSERT INTO prov_tables (rowid, name) VALUES (?, ?)",
                    [(1, "concepts"), (2, "lexemes")])
    rows = [(2, 1, 1), (2, 2, 2), (2, 3, 3), (2, 3, 4), (2, 4, 4),
            (1, 1, 3), (1, 1, 4), (1, 2, 4)]
    con.executemany("INSERT INTO provenance (table_rowid, item_rowid, resource_rowid) "
                    "VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()
    return db, prov


def test_ar_and_arb_count_as_one_language(tmp_path):
    db, prov = _seed_dannet(tmp_path)
    assert baseline_facts(db, (), prov)["languages"] == 2     # Arabic, Danish


def test_unreleased_dannet_and_its_rows_not_counted(tmp_path):
    db, prov = _seed_dannet(tmp_path)
    cygnet = baseline_facts(db, (), prov)
    assert cygnet["wordnets"] == 3        # omw-arb, tufs-ar, omw-da; not dn
    assert cygnet["lexicons"] == 3
    assert cygnet["entries"] == 3         # lexeme 4 came from dn alone
    assert cygnet["synsets"] == 1         # concept 2 came from dn alone


def test_unreleased_without_provenance_omits_sizes(tmp_path):
    db, _ = _seed_dannet(tmp_path)
    cygnet = baseline_facts(db, ())
    assert cygnet["wordnets"] == 3
    assert "entries" not in cygnet and "synsets" not in cygnet


def test_flat_wordnets_toml_finds_the_release_from_its_files(tmp_path):
    """With the [[wordnet]] list, the multilingual release is the URL whose
    files hold a concepts lexicon (language "mul"); the counts are as with
    the old 'mul' key."""
    paths = _seed_build(tmp_path)
    old = build_facts(**paths)
    (paths["raw_wns"] / "omw-kin-0.1.xml").write_text(
        '<LexicalResource><Lexicon id="omw-kin" language="mul" version="0.1"/>'
        '</LexicalResource>')
    paths["toml"].write_text(
        '[[wordnet]]\nurl = "https://github.com/igamasniak/omw-converters/G.xml.xz"\ngloss_language = "el"\n\n'
        '[[wordnet]]\nurl = "https://github.com/bond-lab/wnja/wnja-2.1.tar.xz"\ngloss_language = "ja"\n\n'
        '[[wordnet]]\nurl = "https://github.com/omwn/omw-kinship/omw-kin-0.1.tar.xz"\ngloss_language = "en"\n')
    new = build_facts(**paths)
    assert new["cygnet"] == old["cygnet"]
    assert new["multilingual"] == old["multilingual"] == {"omw-kin": {"languages": 3, "kept": 2}}


def test_english_gloss_facts(tmp_path):
    """Concepts with and without an English gloss, and Step 4's reasons."""
    paths = _seed_build(tmp_path)
    con = sqlite3.connect(paths["db"])
    for rowid in (1, 2, 3, 4):
        con.execute("INSERT INTO concepts (rowid, id, class) VALUES (?, ?, 'noun')",
                    (rowid, f"c{rowid}"))
    # c1: English; c2: a machine translation; c3: Japanese only; c4: none
    for concept, lang, translated in ((1, 1, None), (2, 1, 2), (2, 2, None), (3, 2, None)):
        con.execute("INSERT INTO glosses (concept_rowid, language_rowid, gloss, "
                    "translated_from_rowid) VALUES (?, ?, 'g', ?)", (concept, lang, translated))
    con.commit()
    con.close()
    (paths["cyg_dir"] / "translations-status.json").write_text(
        json.dumps({"without_english": {"not_translated": 1},
                    "left_out": {"wn-a": 5, "wn-b": 2}}))
    facts = build_facts(**paths)["english_glosses"]
    assert facts == {"concepts": 4, "with_english": 2, "without_english": 2,
                     "without_any_gloss": 1, "machine_translated": 1,
                     "reasons": {"no_model": 0, "cili": 0, "not_translated": 1},
                     "left_out_no_gloss": 7}
    assert "english_glosses.without_english" in _mod.flatten({"english_glosses": facts})
