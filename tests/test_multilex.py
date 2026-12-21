"""Tests for multi-lexicon releases linked by a 'mul' concepts lexicon.

Covers cygnet_build/multilex.py (language matching, concept map) and the planning
and manifest steps in 01_clean.py (which member lexicons to
keep, under which language code, and which outputs to reuse).  The
cleaner's handling of a release is tested in test_clean.py, the merge's in
test_lmf_merge.py.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from cygnet_build.clean import CHANGED_SUFFIX, CleanOptions, CleanResult
from cygnet_build.lmf import DIRECTION_SWAP_CONFIG_FILENAME
from cygnet_build.multilex import (
    base_language,
    build_concept_map,
    fix_language,
    ili_or_none,
    is_junk_ili,
    language_problem,
    match_language,
    read_lexicon_header,
)
from cygnet_build.presynth import (
    SOURCES_NAME,
    read_manifest,
    read_manifest_converter,
    source_hash,
    write_manifest,
)

_SCRIPTS = Path(__file__).parent.parent / "cygnet_build" / "steps"


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


batch = _load_script("01_clean")
synth = _load_script("05_merge")

_LMF_HEAD = """\
<?xml version='1.0' encoding='UTF-8'?>
<LexicalResource xmlns:dc="https://globalwordnet.github.io/schemas/dc/">
  <Lexicon id="{id}" label="t" language="{lang}" email="a@b.c"
           license="https://creativecommons.org/licenses/by/4.0/"
           version="0.1" url="https://example.org">
"""
_LMF_TAIL = "  </Lexicon>\n</LexicalResource>\n"

# Concepts lexicon: 'Pa' has an ILI in CILI, 'Fa' and 'Mo' do not yet.
_CONCEPTS = _LMF_HEAD.format(id="kin", lang="mul") + """\
    <LexicalEntry id="kin-e-Pa">
      <Lemma writtenForm="Pa" partOfSpeech="n"/>
      <Sense id="kin-e-Pa-1" synset="kin-Pa" lexicalized="false"/>
    </LexicalEntry>
    <LexicalEntry id="kin-e-Fa">
      <Lemma writtenForm="Fa" partOfSpeech="n"/>
      <Sense id="kin-e-Fa-1" synset="kin-Fa" lexicalized="false"/>
    </LexicalEntry>
    <Synset id="kin-Pa" ili="i100" partOfSpeech="n" lexicalized="false"
            dc:identifier="K:Pa">
      <Definition language="en">a parent</Definition>
    </Synset>
    <Synset id="kin-Fa" ili="in" partOfSpeech="n" lexicalized="false"
            dc:identifier="K:Fa">
      <Definition language="en">a male parent</Definition>
      <SynsetRelation relType="hypernym" target="kin-Pa"/>
    </Synset>
    <Synset id="kin-Mo" ili="in" partOfSpeech="n" lexicalized="false"
            dc:identifier="K:Mo">
      <Definition language="en">a female parent</Definition>
      <SynsetRelation relType="hypernym" target="kin-Pa"/>
    </Synset>
""" + _LMF_TAIL

# A member lexicon: a word for 'Fa', a recorded gap for 'Mo'.
_MEMBER = _LMF_HEAD.format(id="kin-ar", lang="ar") + """\
    <LexicalEntry id="kin-ar-e1">
      <Lemma writtenForm="أب" partOfSpeech="n"/>
      <Sense id="kin-ar-e1-Fa" synset="kin-ar-Fa"/>
    </LexicalEntry>
    <LexicalEntry id="kin-ar-e2">
      <Lemma writtenForm="mother (gap)" partOfSpeech="n"/>
      <Sense id="kin-ar-e2-Mo" synset="kin-ar-Mo" lexicalized="false"/>
    </LexicalEntry>
    <Synset id="kin-ar-Fa" ili="" partOfSpeech="n" dc:identifier="K:Fa">
      <Definition language="en">a male parent</Definition>
    </Synset>
    <Synset id="kin-ar-Mo" ili="" partOfSpeech="n" lexicalized="false"
            dc:identifier="K:Mo">
      <Definition language="en">a female parent</Definition>
    </Synset>
""" + _LMF_TAIL


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# --- Language codes ---------------------------------------------------------

@pytest.mark.parametrize("code, known, expected", [
    ("fr", {"fr", "en"}, "fr"),            # exact
    ("ar", {"arb", "en"}, "arb"),          # macrolanguage
    ("cmn", {"cmn-Hans"}, "cmn-Hans"),     # script only on one side
    ("cmn-Hant", {"cmn-Hans"}, None),      # different scripts
    ("ms", {"zsm"}, "zsm"),
    ("tn", {"tsn"}, "tsn"),
    ("tl", {"fil"}, "fil"),
    ("no", {"nb", "nn"}, "nb"),            # explicit alias
    ("apc", {"arb"}, None),                # varieties stay distinct
    ("sh", {"hr"}, None),                  # Serbo-Croatian is not Croatian
    ("pt", {"pt", "pt-BR"}, "pt"),
    ("xx", {"en"}, None),
])
def test_match_language(code, known, expected):
    assert match_language(code, known) == expected


def test_fix_language():
    assert fix_language("ua") == "uk"
    assert fix_language("en") == "en"
    assert fix_language(None) is None


def test_build_concept_map(tmp_path):
    concepts = build_concept_map(_write(tmp_path / "kin.xml", _CONCEPTS))
    assert concepts["K:Pa"] == "i100"
    assert concepts["K:Fa"] is None


@pytest.mark.parametrize("value, ili, junk", [
    ("i100", "i100", False), ("", None, False), ("in", None, False), (None, None, False),
    (" i100", None, True), ("i100 ", None, True), ("I100", None, True), ("i", None, True),
    ("100", None, True), ("i1a", None, True),
])
def test_only_an_ili_is_an_ili(value, ili, junk):
    assert ili_or_none(value) == ili
    assert is_junk_ili(value) == junk


def test_read_lexicon_header(tmp_path):
    h = read_lexicon_header(_write(tmp_path / "m.xml", _MEMBER))
    assert (h.id, h.version, h.language) == ("kin-ar", "0.1", "ar")


# --- Converter in shared-concept mode ----------------------------------------

def _raw_release(tmp_path: Path) -> tuple[Path, Path]:
    raw = tmp_path / "raw_wns"
    raw.mkdir()
    _write(raw / "kin-0.1.xml", _CONCEPTS)
    _write(raw / "kin-ar-0.1.xml", _MEMBER)
    _write(raw / "kin-xx-0.1.xml", _MEMBER.replace('"kin-ar"', '"kin-xx"')
           .replace('language="ar"', 'language="xx"'))
    _write(raw / "omw-arb.xml", _LMF_HEAD.format(id="omw-arb", lang="arb") + _LMF_TAIL)
    toml = _write(tmp_path / "wordnets.toml",
                  'arb = ["https://example.org/omw-arb-2.0.tar.xz"]\n'
                  'mul = ["file:///somewhere/kin-0.1.tar.xz"]\n')
    return raw, toml


def test_plan_keeps_only_languages_with_a_wordnet(tmp_path):
    raw, toml = _raw_release(tmp_path)
    files = batch.collect_xml_files(toml, raw)
    options, skip = batch.plan_multilexicon(toml, raw, files, all_languages=False)
    assert options[raw / "kin-0.1.xml"].shared.role == "concepts"
    assert options[raw / "kin-ar-0.1.xml"].shared.role == "member"
    assert options[raw / "kin-ar-0.1.xml"].language == "arb"
    assert skip == {raw / "kin-xx-0.1.xml"}


def test_plan_all_languages(tmp_path):
    raw, toml = _raw_release(tmp_path)
    files = batch.collect_xml_files(toml, raw)
    options, skip = batch.plan_multilexicon(toml, raw, files, all_languages=True)
    assert skip == set()
    assert options[raw / "kin-xx-0.1.xml"].language == "xx"


def test_plan_without_mul_key(tmp_path):
    raw, _ = _raw_release(tmp_path)
    toml = _write(tmp_path / "plain.toml",
                  'arb = ["https://example.org/omw-arb-2.0.tar.xz"]\n')
    files = batch.collect_xml_files(toml, raw)
    assert batch.plan_multilexicon(toml, raw, files, all_languages=False) == ({}, set())


def _cyg(path: Path, rid: str, language: str = "en") -> Path:
    """A .cyg file with only its header."""
    return _write(path, f'<CygnetResource id="{rid}" label="t" version="1" '
                        f'language="{language}"/>')


def test_merge_order_puts_concepts_files_before_their_members(tmp_path):
    ar = _cyg(tmp_path / "kin-ar-0.1.cyg", "kin-ar", "arb")
    mul = _cyg(tmp_path / "kin-0.1.cyg", "kin", "mul")
    assert synth.merge_order([ar, mul]) == [mul, ar]


@pytest.mark.parametrize("code, problem", [
    ("en", None), ("cmn-Hans", None), ("mul", None), ("uk", None),
    ("obj", "invalid"), ("ua", "invalid"), ("", "missing"), (None, "missing"),
    ("qgu", "private use"), ("qaa", "private use"), ("x-foo", "private use"),
])
def test_language_problem(code, problem):
    assert language_problem(code) == problem


def test_unusable_languages_are_skipped(tmp_path, capsys):
    good = _write(tmp_path / "a.xml", _LMF_HEAD.format(id="a", lang="fr") + _LMF_TAIL)
    bad = _write(tmp_path / "b.xml", _LMF_HEAD.format(id="b", lang="qgu") + _LMF_TAIL)
    fixed = _write(tmp_path / "c.xml", _LMF_HEAD.format(id="c", lang="ua") + _LMF_TAIL)
    assert batch.drop_unusable_languages([good, bad, fixed]) == [good, fixed]
    assert "private use language code 'qgu'" in capsys.readouterr().out


def test_synthesise_merges_only_planned_files(tmp_path, capsys):
    from cygnet_build.format import cyg
    from cygnet_build.mtg import SourceGloss, Translation, write_translations

    for name in ("cili.cyg", "oewn-2025+.cyg", "oewn-2025.cyg", "mtg.cyg"):
        _cyg(tmp_path / name, name.split("-")[0].removesuffix(".cyg"))
    cyg.write_cyg(tmp_path / "kin-0.1.cyg", cyg.Header("kin", "K", "0.1", "da"),
                  [cyg.Concept("kin.s1", "noun"), cyg.Gloss("kin.s1", "da", "en far")])
    _write(tmp_path / "manifest.txt", "oewn-2025+.cyg\nkin-0.1.cyg\n")
    # one translation file, with a translation of a gloss of a wordnet
    # not in the build (gone)
    glosses = [SourceGloss("kin.s1", "da", "en far"), SourceGloss("gone.s1", "da", "en mor")]
    write_translations(tmp_path / "translations.cyg.gz", glosses,
                       {g.key: Translation(g.text.upper(), "m") for g in glosses}, "m")
    files = synth.select_files(tmp_path, tmp_path / "sel")
    # CILI is always merged, and the translations of the planned wordnets'
    # glosses; the stale base edition and an old mtg.cyg are not
    assert [f.name for f in files] == ["cili.cyg", "kin-0.1.cyg", "oewn-2025+.cyg",
                                       "translations-selected.cyg.gz"]
    assert files[-1].parent == tmp_path / "sel"
    assert [r.definiendum for r in cyg.iter_records(files[-1])] == ["kin.s1"]
    out = capsys.readouterr().out
    assert "oewn-2025.cyg" in out and "mtg.cyg" in out
    assert "translations.cyg.gz" not in out.split("Ignoring")[1].splitlines()[0]


def test_synthesise_without_manifest_merges_everything(tmp_path):
    for name in ("cili.cyg", "a-1.cyg", "b-1.cyg"):
        _cyg(tmp_path / name, name.removesuffix(".cyg"))
    _write(tmp_path / "notes.txt", "not a .cyg file")
    assert len(synth.select_files(tmp_path)) == 3


def test_merge_order_puts_low_trust_last_worst_last(tmp_path, monkeypatch):
    """Low-trust wordnets go after all others (worst last) but before mtg."""
    monkeypatch.setattr(synth, "LOW_TRUST_RESOURCES", ("Uz-uz", "bad-xx"))
    ids = {"Uz-uz-1.0.cyg": "Uz-uz", "bad-xx-2.cyg": "bad-xx", "cili.cyg": "cili",
           "fr-1.cyg": "fr", "mtg.cyg": "mtg", "oewn-2025.cyg": "oewn", "zz-1.cyg": "zz"}
    for name, rid in ids.items():
        _cyg(tmp_path / name, rid)
    order = [f.name for f in synth.merge_order(sorted(tmp_path.glob("*.cyg")))]
    assert order == ["cili.cyg", "oewn-2025.cyg", "fr-1.cyg", "zz-1.cyg",
                     "bad-xx-2.cyg", "Uz-uz-1.0.cyg", "mtg.cyg"]


class _FakeCleaner:
    """Stands in for LmfCleaner: reads the header, writes a stub."""

    def __init__(self, source, cili, options=None):
        self.source = Path(source)

    def clean(self, out_dir, cyg_dir=None, write_lmf=True):
        h = read_lexicon_header(self.source)
        out = Path(out_dir) / f"{h.id}-{h.version}.xml"
        if write_lmf:
            out.write_text("<LexicalResource/>")
        log = out.with_name(out.stem + "_log.json")
        log.write_text('{"changes": {}, "cyg": {"languages": ["ar"]}}')
        cyg = None
        if cyg_dir is not None:
            cyg = Path(cyg_dir) / f"{h.id}-{h.version}.cyg"
            cyg.write_text("<CygnetResource/>")
        return CleanResult(out, log, False, cyg, ("ar",))


def _run_batch(tmp_path, monkeypatch, presynth_files: dict[str, str],
               with_lmf: bool = True) -> Path:
    """Run Step 1 (with --with-lmf unless told otherwise) on the test
    release with presynth_files already in place (each .xml with the .cyg
    file and log a reusable output has)."""
    raw, toml = _raw_release(tmp_path)
    out = tmp_path / "presynth"
    out.mkdir(exist_ok=True)
    (tmp_path / "cyg").mkdir(exist_ok=True)
    for name, text in presynth_files.items():
        _write(out / name, text)
        if name.endswith(".xml"):
            stem = name.removesuffix(".xml")
            _write(tmp_path / "cyg" / f"{stem}.cyg", "<old/>")
            _write(out / f"{stem}_log.json", '{"cyg": {"languages": ["ar"]}}')
    cili = _write(tmp_path / "cili.tsv",
                  "ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n"
                  "i100\t1\t\tpwn-3.0:00000001-n\td\n")
    monkeypatch.setattr(batch.clean, "LmfCleaner", _FakeCleaner)
    batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw, output_dir=out,
                    with_lmf=with_lmf)
    return out


def _current_converter() -> str:
    return source_hash(batch.CLEANER_SOURCES)


def test_batch_applies_direction_swaps_from_output_dir(tmp_path, monkeypatch):
    """The swap config Step 0 writes into the output directory reaches the
    cleaner of the lexicon it names, and no other."""
    seen: dict[str, CleanOptions] = {}

    class Recording(_FakeCleaner):
        def __init__(self, source, cili, options=None):
            super().__init__(source, cili, options)
            seen[self.source.name] = options

    raw, toml = _raw_release(tmp_path)
    out = tmp_path / "presynth"
    out.mkdir()
    measured = {"reversed": 5, "comparable": 5, "reversed_share": 1.0, "swapped": True}
    paired = {"reversed": None, "comparable": None, "reversed_share": None, "swapped": True}
    _write(out / DIRECTION_SWAP_CONFIG_FILENAME,
           json.dumps({"kin-ar": {"hypernym": measured, "hyponym": paired}}))
    cili = _write(tmp_path / "cili.tsv",
                  "ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n"
                  "i100\t1\t\tpwn-3.0:00000001-n\td\n")
    monkeypatch.setattr(batch.clean, "LmfCleaner", Recording)

    batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw, output_dir=out)

    assert seen["kin-ar-0.1.xml"].direction_swaps == frozenset({"hypernym", "hyponym"})
    assert set(seen["kin-ar-0.1.xml"].swap_stats) == {"hypernym"}
    assert seen["kin-0.1.xml"].direction_swaps == frozenset()


def test_batch_members_require_the_cleaned_concepts_version(tmp_path, monkeypatch):
    """The concepts file is cleaned first; a member then Requires the
    version its cleaned output carries, suffix included."""
    seen: dict[str, CleanOptions] = {}

    class Suffixing(_FakeCleaner):
        def __init__(self, source, cili, options=None):
            super().__init__(source, cili, options)
            seen[self.source.name] = options

        def clean(self, out_dir, cyg_dir=None, write_lmf=True):
            h = read_lexicon_header(self.source)
            version = h.version + CHANGED_SUFFIX if h.language == "mul" else h.version
            out = Path(out_dir) / f"{h.id}-{h.version}.xml"
            out.write_text(f'<LexicalResource><Lexicon id="{h.id}" version="{version}" '
                           f'language="{h.language}"/></LexicalResource>')
            log = out.with_name(out.stem + "_log.json")
            log.write_text('{"changes": {}}')
            return CleanResult(out, log, True)

    raw, toml = _raw_release(tmp_path)
    out = tmp_path / "presynth"
    cili = _write(tmp_path / "cili.tsv",
                  "ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n"
                  "i100\t1\t\tpwn-3.0:00000001-n\td\n")
    monkeypatch.setattr(batch.clean, "LmfCleaner", Suffixing)

    batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw, output_dir=out,
                    with_lmf=True)

    assert list(seen)[0] == "kin-0.1.xml"
    assert seen["kin-ar-0.1.xml"].requires == ("kin", "0.1" + CHANGED_SUFFIX)


def test_batch_records_where_each_file_came_from(tmp_path, monkeypatch):
    """sources.json names, per lexicon, the cleaned file, its wordnets.toml
    URL and supporting-files stem, and the concepts lexicon a member of a
    release Requires."""
    out = _run_batch(tmp_path, monkeypatch, {})

    sources = json.loads((out / SOURCES_NAME).read_text(encoding="utf-8"))
    assert sources["kin-ar"] == {"file": "kin-ar-0.1.xml", "url": "file:///somewhere/kin-0.1.tar.xz",
                                 "extras": "kin", "requires": "kin"}
    assert sources["kin"]["requires"] is None
    assert sources["omw-arb"] == {"file": "omw-arb-0.1.xml", "url": "https://example.org/omw-arb-2.0.tar.xz",
                                  "extras": "omw-arb", "requires": None}
    assert "kin-xx" not in sources   # skipped: no other wordnet for the language


def test_a_file_belongs_to_the_url_with_the_longest_matching_name(tmp_path):
    """LatinWordNet_revised.xml begins as LatinWordNet.xml.xz does, but is
    the other URL's, in whichever order the two are listed."""
    for name in ("LatinWordNet.xml", "LatinWordNet_revised.xml"):
        _write(tmp_path / name, "<x/>")
    entries = [f'[[wordnet]]\nurl = "https://x/{stem}.xml.xz"\ngloss_language = "en"\n'
               f'publications = ["{key}"]\n'
               for stem, key in (("LatinWordNet", "a2004plain"), ("LatinWordNet_revised", "b2020revised"))]
    for text in ("".join(entries), "".join(reversed(entries))):
        found = batch.sources_by_file(_write(tmp_path / "w.toml", text), tmp_path)
        assert {path.name: source.publications for path, source in found.items()} == {
            "LatinWordNet.xml": ("a2004plain",), "LatinWordNet_revised.xml": ("b2020revised",)}


def test_batch_records_the_publications(tmp_path, monkeypatch):
    """Every lexicon of a source gets the source's publications."""
    raw, _ = _raw_release(tmp_path)
    toml = _write(tmp_path / "new.toml",
                  '[[wordnet]]\nurl = "https://example.org/omw-arb-2.0.tar.xz"\ngloss_language = "en"\n'
                  '[[wordnet]]\nurl = "file:///somewhere/kin-0.1.tar.xz"\ngloss_language = "en"\n'
                  'publications = ["a2020kin"]\n')
    cili = _write(tmp_path / "cili.tsv", "ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n")
    monkeypatch.setattr(batch.clean, "LmfCleaner", _FakeCleaner)
    batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw,
                    output_dir=tmp_path / "presynth", with_lmf=True)
    sources = json.loads((tmp_path / "presynth" / SOURCES_NAME).read_text(encoding="utf-8"))
    assert sources["kin"]["publications"] == sources["kin-ar"]["publications"] == ["a2020kin"]
    assert "publications" not in sources["omw-arb"]


def test_batch_writes_manifest(tmp_path, monkeypatch):
    """Step 1 lists both cleaned and reused outputs in the manifest."""
    manifest = f"# converter {_current_converter()}\nkin-ar-0.1.xml\n"
    out = _run_batch(tmp_path, monkeypatch, {
        "manifest.txt": manifest,
        "kin-ar-0.1.xml": "<old/>",           # reused
        "stale-9.xml": "<LexicalResource/>",  # not planned
    })
    assert sorted(read_manifest(out)) == [
        "kin-0.1.xml", "kin-ar-0.1.xml", "omw-arb-0.1.xml"]
    assert read_manifest_converter(out) == _current_converter()


def test_batch_reuses_output_of_same_converter(tmp_path, monkeypatch):
    """An output the same cleaner made is not cleaned again."""
    manifest = f"# converter {_current_converter()}\nkin-ar-0.1.xml\n"
    out = _run_batch(tmp_path, monkeypatch, {
        "manifest.txt": manifest, "kin-ar-0.1.xml": "<old/>"})
    assert (out / "kin-ar-0.1.xml").read_text() == "<old/>"


@pytest.mark.parametrize("manifest", [
    "# converter 0123456789abcdef\nkin-ar-0.1.xml\n",  # another cleaner
    "kin-ar-0.1.xml\n",                                 # made before hashes
    None,                                               # no manifest
])
def test_batch_reconverts_output_of_other_converter(tmp_path, monkeypatch, manifest):
    """An output from another or unknown cleaner is cleaned again."""
    files = {"kin-ar-0.1.xml": "<old/>"}
    if manifest is not None:
        files["manifest.txt"] = manifest
    out = _run_batch(tmp_path, monkeypatch, files)
    assert (out / "kin-ar-0.1.xml").read_text() == "<LexicalResource/>"


def test_batch_without_lmf_writes_no_lmf_but_the_logs(tmp_path, monkeypatch):
    """Without --with-lmf no cleaned WN-LMF file is written, one left by
    an earlier build is removed, and the logs and .cyg files still are."""
    manifest = f"# converter {_current_converter()}\nkin-ar-0.1.xml\n"
    out = _run_batch(tmp_path, monkeypatch, {
        "manifest.txt": manifest, "kin-ar-0.1.xml": "<old/>"}, with_lmf=False)
    assert not list(out.glob("*-0.1.xml"))
    assert (out / "kin-ar-0.1_log.json").exists()
    assert sorted(p.name for p in (tmp_path / "cyg").glob("*-0.1.cyg")) == [
        "kin-0.1.cyg", "kin-ar-0.1.cyg", "omw-arb-0.1.cyg"]
    assert sorted(read_manifest(tmp_path / "cyg")) == [
        "kin-0.1.cyg", "kin-ar-0.1.cyg", "omw-arb-0.1.cyg"]


def test_batch_writes_cili_cyg(tmp_path, monkeypatch):
    """Step 1 writes CILI as cili.cyg beside the cleaned files."""
    from cygnet_build.format import cyg
    _run_batch(tmp_path, monkeypatch, {}, with_lmf=False)
    records = cyg.read_cyg(tmp_path / "cyg" / "cili.cyg")[1]
    assert [r.id for r in records if isinstance(r, cyg.Concept)] == ["cili.i100"]


def test_batch_reconverts_output_not_in_manifest(tmp_path, monkeypatch):
    """An output the manifest does not list is cleaned again."""
    manifest = f"# converter {_current_converter()}\nomw-arb-0.1.xml\n"
    out = _run_batch(tmp_path, monkeypatch, {
        "manifest.txt": manifest, "kin-ar-0.1.xml": "<old/>"})
    assert (out / "kin-ar-0.1.xml").read_text() == "<LexicalResource/>"


def test_source_hash_changes_with_content(tmp_path):
    a = _write(tmp_path / "a.py", "x = 1\n")
    first = source_hash([a])
    assert source_hash([a]) == first and len(first) == 16
    a.write_text("x = 2\n")
    assert source_hash([a]) != first


def test_manifest_round_trip(tmp_path):
    write_manifest(tmp_path, ["a-1.xml", "b-2.xml"], "0123456789abcdef")
    assert read_manifest(tmp_path) == ["a-1.xml", "b-2.xml"]
    assert read_manifest_converter(tmp_path) == "0123456789abcdef"
    write_manifest(tmp_path, ["a-1.xml"])
    assert read_manifest(tmp_path) == ["a-1.xml"]
    assert read_manifest_converter(tmp_path) is None


def test_batch_in_worker_processes_matches_one_at_a_time(tmp_path):
    """--jobs: the real cleaner run in worker processes writes the same
    files, manifest and sources as one at a time, and members still
    Require the version their concepts file was cleaned to."""
    cili_text = ("ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n"
                 "i100\t1\t\tpwn-3.0:00000001-n\td\n")
    outputs = {}
    for jobs in (1, 3):
        work = tmp_path / f"jobs{jobs}"
        work.mkdir()
        raw, toml = _raw_release(work)
        cili = _write(work / "cili.tsv", cili_text)
        out = work / "presynth"
        errors = batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw,
                                 output_dir=out, jobs=jobs, with_lmf=True)
        assert errors == 0
        outputs[jobs] = {p.name: p.read_bytes() for p in sorted(out.iterdir())
                         if p.suffix in (".xml", ".json") and not p.name.endswith("_log.json")}
    assert len(outputs[1]) > 2
    assert outputs[3] == outputs[1]


@pytest.mark.parametrize("gib, cpus, expected", [(16, 16, 4), (64, 16, 8), (64, 2, 2), (2, 8, 1)])
def test_default_jobs_fit_in_half_the_memory(monkeypatch, gib, cpus, expected):
    pages = {"SC_PHYS_PAGES": gib * 1024**3 // 4096, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(batch.os, "sysconf", pages.__getitem__)
    monkeypatch.setattr(batch.os, "cpu_count", lambda: cpus)
    assert batch.default_jobs() == expected


@pytest.mark.parametrize("tag,code", [
    ("en", "en"), ("arb", "ar"), ("cmn-Hans", "zh"), ("zsm", "ms"), ("pt-BR", "pt"),
    ("nb", "nb"), ("no", "nb"), ("grc", "grc"), ("not a tag", "not a tag"),
])
def test_base_language(tag, code):
    assert base_language(tag) == code
