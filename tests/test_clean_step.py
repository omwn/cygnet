"""Tests for Step 1 (cygnet_build/steps/01_clean.py) with the [[wordnet]]
list in wordnets.toml: .cyg outputs, .cyg sources and language codes."""

import shutil
from pathlib import Path

import pytest

from cygnet_build.format.cyg import read_cyg, read_header, validate
from cygnet_build.languages import LanguageLevelError
from cygnet_build.presynth import read_manifest

from test_multilex import _CONCEPTS, _LMF_HEAD, _LMF_TAIL, _MEMBER, _write, batch

_FIXTURE = Path(__file__).parent / "wordnets" / "cyg-zz.cyg"
_CILI = ("ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n"
         "i100\t1\t\tpwn-3.0:00000001-n\td\n")
_ARB = _LMF_HEAD.format(id="omw-arb", lang="arb") + """\
    <LexicalEntry id="omw-arb-e1">
      <Lemma writtenForm="كلب" partOfSpeech="n"/>
      <Sense id="omw-arb-e1-1" synset="omw-arb-1"/>
    </LexicalEntry>
    <Synset id="omw-arb-1" ili="i100" partOfSpeech="n">
      <Definition>a dog...</Definition>
    </Synset>
""" + _LMF_TAIL


def _work(tmp_path: Path, toml: str, extra: dict[str, str] | None = None):
    raw = tmp_path / "raw_wns"
    raw.mkdir()
    _write(raw / "kin-0.1.xml", _CONCEPTS)
    _write(raw / "kin-ar-0.1.xml", _MEMBER)
    _write(raw / "omw-arb.xml", _ARB)
    for name, text in (extra or {}).items():
        _write(raw / name, text)
    return raw, _write(tmp_path / "wordnets.toml", toml), _write(tmp_path / "cili.tsv", _CILI)


_TOML = """\
[[wordnet]]
url = "https://example.org/omw-arb-2.0.tar.xz"
gloss_language = "ar"
truncated_suffixes = ["..."]

[[wordnet]]
url = "file:///somewhere/kin-0.1.tar.xz"
gloss_language = "en"
"""


def _run(tmp_path, toml=_TOML, extra=None, **kwargs):
    raw, toml_path, cili = _work(tmp_path, toml, extra)
    out = tmp_path / "presynth"
    errors = batch.clean_all(cili_file=cili, toml_path=toml_path, raw_wns_dir=raw,
                             output_dir=out, cyg_dir=tmp_path / "cyg", **kwargs)
    return errors, out, tmp_path / "cyg"


def test_release_is_recognised_from_its_contents(tmp_path):
    """Without a 'mul' key, the URL whose files hold a concepts lexicon
    is a multi-lexicon release, planned as before."""
    raw, toml, _cili = _work(tmp_path, _TOML)
    files = batch.collect_xml_files(toml, raw)
    options, skip = batch.plan_multilexicon(toml, raw, files, all_languages=False)
    assert options[raw / "kin-0.1.xml"].shared.role == "concepts"
    assert options[raw / "kin-ar-0.1.xml"].language == "arb"
    assert skip == set()


def test_old_format_still_works(tmp_path):
    raw, toml, _cili = _work(tmp_path, 'arb = ["https://example.org/omw-arb-2.0.tar.xz"]\n'
                                       'mul = ["file:///somewhere/kin-0.1.tar.xz"]\n')
    with pytest.warns(DeprecationWarning):
        files = batch.collect_xml_files(toml, raw)
    with pytest.warns(DeprecationWarning):
        options, _skip = batch.plan_multilexicon(toml, raw, files, all_languages=False)
    assert options[raw / "kin-ar-0.1.xml"].shared.role == "member"


def test_writes_a_cyg_file_per_source(tmp_path):
    errors, out, cyg = _run(tmp_path)
    assert errors == 0
    names = sorted(p.name for p in cyg.glob("*.cyg"))
    assert names == ["cili.cyg", "kin-0.1.cyg", "kin-ar-0.1.cyg", "omw-arb-0.1.cyg"]
    assert read_manifest(cyg) == ["kin-0.1.cyg", "kin-ar-0.1.cyg", "omw-arb-0.1.cyg"]
    for name in names:
        assert validate(cyg / name) == []
    header, records = read_cyg(cyg / "omw-arb-0.1.cyg")
    assert header.language == "ar"
    assert header.built_by.startswith("cygnet-clean ")
    gloss = next(r for r in records if type(r).__name__ == "Gloss")
    assert gloss.truncated                     # truncated_suffixes from wordnets.toml
    # the cleaned WN-LMF is only written with --with-lmf; the log is
    assert not (out / "omw-arb-0.1.xml").exists()
    assert (out / "omw-arb-0.1_log.json").exists()


def test_reuses_only_with_the_cyg_file(tmp_path):
    _run(tmp_path)
    raw, toml, cili = tmp_path / "raw_wns", tmp_path / "wordnets.toml", tmp_path / "cili.tsv"
    (tmp_path / "cyg" / "omw-arb-0.1.cyg").unlink()
    batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw,
                    output_dir=tmp_path / "presynth", cyg_dir=tmp_path / "cyg")
    assert (tmp_path / "cyg" / "omw-arb-0.1.cyg").exists()


def test_gloss_language_from_wordnets_toml(tmp_path):
    """A gloss without a language of its own takes the wordnets.toml
    gloss_language, and changing it cleans the source again."""
    _run(tmp_path, _TOML.replace('gloss_language = "ar"', 'gloss_language = "en"'))
    _header, records = read_cyg(tmp_path / "cyg" / "omw-arb-0.1.cyg")
    assert [r.language for r in records if type(r).__name__ == "Gloss"] == ["en"]
    raw, toml, cili = tmp_path / "raw_wns", tmp_path / "wordnets.toml", tmp_path / "cili.tsv"
    toml.write_text(_TOML, encoding="utf-8")
    batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw,
                    output_dir=tmp_path / "presynth", cyg_dir=tmp_path / "cyg")
    _header, records = read_cyg(tmp_path / "cyg" / "omw-arb-0.1.cyg")
    assert [r.language for r in records if type(r).__name__ == "Gloss"] == ["ar"]


def test_step_reports_where_gloss_languages_came_from(tmp_path, capsys):
    """Step 1 prints, per source, how many glosses took their language
    from the source's label and how many from gloss_language, also when it
    reuses the source's earlier output."""
    labelled = _ARB.replace("<Definition>a dog...</Definition>",
                            '<Definition language="en">a dog...</Definition>'
                            "<Definition>كلب أليف</Definition>")
    _run(tmp_path, extra={"omw-arb.xml": labelled})
    out = capsys.readouterr().out
    assert "Gloss languages: from the source's labels en 1; from gloss_language ar 1" in out
    raw, toml, cili = tmp_path / "raw_wns", tmp_path / "wordnets.toml", tmp_path / "cili.tsv"
    batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw,
                    output_dir=tmp_path / "presynth", cyg_dir=tmp_path / "cyg")
    out = capsys.readouterr().out
    assert "Reusing omw-arb-0.1.xml" in out
    assert "Gloss languages: from the source's labels en 1; from gloss_language ar 1" in out


def test_step_reports_the_wn_lmf_files_that_are_not_valid(tmp_path, capsys):
    """With the WN-LMF files, Step 1 says which are not valid against the
    DTD, also when it reuses them; that is not an error of the build."""
    bad = _ARB.replace('id="omw-arb-e1"', "id=\"omw-arb-e'1\"")
    errors, out_dir, _cyg = _run(tmp_path, extra={"omw-arb.xml": bad}, with_lmf=True)
    out = capsys.readouterr().out
    assert errors == 0 and (out_dir / "omw-arb-0.1.xml").exists()
    assert "DTD: not valid, 1 error(s); the first: line " in out
    assert "DTD:       2 of 3 WN-LMF files valid: not valid omw-arb-0.1.xml (1)" in out
    raw, toml, cili = tmp_path / "raw_wns", tmp_path / "wordnets.toml", tmp_path / "cili.tsv"
    assert batch.clean_all(cili_file=cili, toml_path=toml, raw_wns_dir=raw, output_dir=out_dir,
                           cyg_dir=tmp_path / "cyg", with_lmf=True) == 0
    out = capsys.readouterr().out
    assert "Reusing omw-arb-0.1.xml" in out
    assert "DTD:       2 of 3 WN-LMF files valid: not valid omw-arb-0.1.xml (1)" in out


def test_step_says_nothing_of_the_dtd_without_the_wn_lmf_files(tmp_path, capsys):
    _run(tmp_path)
    assert "DTD" not in capsys.readouterr().out


def test_labelled_source_with_an_unlabelled_gloss_fails(tmp_path, capsys):
    """gloss_language = "labelled" for a source that leaves a gloss
    unlabelled: that source fails to clean, and the step reports an error."""
    errors, _out, cyg = _run(tmp_path, _TOML.replace('gloss_language = "ar"',
                                                     'gloss_language = "labelled"'))
    assert errors == 1
    assert "labels every gloss" in capsys.readouterr().out
    assert not (cyg / "omw-arb-0.1.cyg").exists()


def test_language_override(tmp_path):
    toml = _TOML.replace('truncated_suffixes = ["..."]', 'language = "apc"')
    errors, _out, cyg = _run(tmp_path, toml)
    assert errors == 0
    assert read_header(cyg / "omw-arb-0.1.cyg").language == "apc"


def test_invalid_language_fails_that_source(tmp_path, capsys):
    bad = _LMF_HEAD.format(id="bad", lang="qgu") + _LMF_TAIL
    toml = _TOML + '\n[[wordnet]]\nurl = "https://example.org/bad.xml"\ngloss_language = "en"\n'
    errors, _out, cyg = _run(tmp_path, toml, {"bad.xml": bad})
    assert errors == 1
    assert "private use language code 'qgu'" in capsys.readouterr().out
    assert not (cyg / "bad-0.1.cyg").exists()
    assert (cyg / "omw-arb-0.1.cyg").exists()


def test_cyg_source_is_validated_and_copied_unchanged(tmp_path):
    toml = _TOML + '\n[[wordnet]]\nurl = "https://example.org/cyg-zz.cyg"\ngloss_language = "en"\n'
    errors, _out, cyg = _run(tmp_path, toml, {"cyg-zz.cyg": _FIXTURE.read_text()})
    assert errors == 0
    assert (cyg / "cyg-zz.cyg").read_bytes() == _FIXTURE.read_bytes()
    assert "cyg-zz.cyg" in read_manifest(cyg)
    # it is not mistaken for a WN-LMF source
    assert not list((tmp_path / "presynth").glob("cyg-zz*"))


def test_invalid_cyg_source_is_an_error(tmp_path, capsys):
    bad = _FIXTURE.read_text().replace('class="noun"', 'class="unk"', 1)
    toml = _TOML + '\n[[wordnet]]\nurl = "https://example.org/cyg-zz.cyg"\ngloss_language = "en"\n'
    errors, _out, cyg = _run(tmp_path, toml, {"cyg-zz.cyg": bad})
    assert errors == 1
    assert "not a valid .cyg file" in capsys.readouterr().out
    assert not (cyg / "cyg-zz.cyg").exists()


def test_languages_at_two_levels_stop_the_build(tmp_path):
    """A .cyg source is not cleaned, so its codes can be off-level; the
    assertion over every code of the build stops it."""
    off_level = _FIXTURE.read_text().replace('language="de"', 'language="ar-Arab"')
    toml = _TOML + '\n[[wordnet]]\nurl = "https://example.org/cyg-zz.cyg"\ngloss_language = "en"\n'
    with pytest.raises(LanguageLevelError, match="ar-Arab"):
        _run(tmp_path, toml, {"cyg-zz.cyg": off_level})


def test_cyg_url_stem():
    from cygnet_build.multilex import url_stem
    assert url_stem("https://example.org/somewn-1.2.cyg.xz") == "somewn"
    assert url_stem("file:///x/abc.cyg") == "abc"


def test_fixture_copy_helper(tmp_path):
    shutil.copy(_FIXTURE, tmp_path / "cyg-zz.cyg")
    assert batch.copy_cyg_source(tmp_path / "cyg-zz.cyg", tmp_path) == "cyg-zz.cyg"
