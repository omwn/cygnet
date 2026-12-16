"""Tests for cygnet_build/linker.py beyond the matching ones in test_example_matching."""

import importlib

import pytest
import spacy

from cygnet_build import linker as linker_module
from cygnet_build.linker import (
    _SPACY_FALLBACK,
    ExampleLinker,
    _spacy_candidates,
    strip_arabic_marks,
    writes_arabic_script,
)


def test_doc_cache_bounded(monkeypatch):
    """The spaCy document cache drops the least recently used document."""
    monkeypatch.setattr(linker_module, "DOC_CACHE_SIZE", 2)
    linker = ExampleLinker("en")
    linker.nlp = lambda text: object()
    first = linker.get_doc("a")
    linker.get_doc("b")
    assert linker.get_doc("a") is first  # cache hit; "b" is now the oldest

    linker.get_doc("c")

    assert list(linker.doc_cache) == ["a", "c"]


def test_norwegian_macrolanguage_gets_the_bokmal_models():
    """'no' (the kinship release's Norwegian) is Bokmal, as in the build."""
    assert _spacy_candidates("no")[0] == "nb_core_news_sm"
    assert ExampleLinker("no").model_language == "nb"


def test_spacy_candidates_use_the_model_language():
    assert _spacy_candidates("cmn-Hans") == ["zh_core_web_sm", "zh_core_news_sm", _SPACY_FALLBACK]
    assert _spacy_candidates("arb") == ["ar_core_news_sm", _SPACY_FALLBACK]


def _fake_spacy(monkeypatch, installed: set[str], published: set[str]) -> list[str]:
    """Stand in for spaCy's model registry and loader; returns the list
    that the names of downloaded models are appended to."""
    downloaded: list[str] = []
    monkeypatch.setattr(spacy.util, "get_installed_models", lambda: sorted(installed))
    # spacy.cli.download is also a function of spacy.cli: take the module
    download = importlib.import_module("spacy.cli.download")
    monkeypatch.setattr(linker_module, "_published_models", lambda: {name: ["1.0"] for name in published})
    monkeypatch.setattr(download, "get_version", lambda name, compat: "1.0")
    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: downloaded.append(cmd[-1].split("/")[-2]))

    def load(name, disable=()):
        if name not in installed and f"{name}-1.0" not in downloaded:
            raise OSError(f"{name} is not installed")
        return f"<{name}>"

    monkeypatch.setattr(spacy, "load", load)
    return downloaded


def test_language_model_is_downloaded_though_the_fallback_is_installed(monkeypatch):
    """An installed multilingual model must not stand in for the language's
    own model, which is only not downloaded yet."""
    downloaded = _fake_spacy(monkeypatch, {_SPACY_FALLBACK}, {"fi_core_news_sm", _SPACY_FALLBACK})
    linker = ExampleLinker("fi")
    assert linker._load_spacy_model(_spacy_candidates("fi"), []) == "<fi_core_news_sm>"
    assert linker.model == "fi_core_news_sm"
    assert downloaded == ["fi_core_news_sm-1.0"]


def test_installed_language_model_needs_no_download(monkeypatch):
    downloaded = _fake_spacy(monkeypatch, {"en_core_web_sm"}, set())
    linker = ExampleLinker("en")
    assert linker._load_spacy_model(_spacy_candidates("en"), []) == "<en_core_web_sm>"
    assert downloaded == []


def test_unpublished_model_is_not_downloaded(monkeypatch):
    """spaCy has no Latvian model: nothing is fetched, and with only the
    language's candidates there is nothing to load."""
    downloaded = _fake_spacy(monkeypatch, {_SPACY_FALLBACK}, {_SPACY_FALLBACK})
    linker = ExampleLinker("lv")
    with pytest.raises(RuntimeError):
        linker._load_spacy_model(_spacy_candidates("lv")[:-1], [])
    assert downloaded == []


class TestLoadOrder:
    """load(): the language's spaCy model, else UDPipe, else multilingual."""

    @pytest.fixture
    def tried(self, monkeypatch):
        tried: list = []
        monkeypatch.setattr(linker_module, "WordNetLemmatizer", lambda: None)
        monkeypatch.setattr(linker_module.nltk.data, "find", lambda name: None)
        return tried

    def _spacy(self, tried, available):
        def load(candidates, disable):
            tried.append(tuple(candidates))
            for name in candidates:
                if name in available:
                    return f"<{name}>"
            raise RuntimeError("none")
        return load

    def test_spacy_model_of_the_language_first(self, tried, monkeypatch):
        linker = ExampleLinker("fr")
        monkeypatch.setattr(linker, "_load_spacy_model", self._spacy(tried, {"fr_core_news_sm"}))
        monkeypatch.setattr(linker, "_load_udpipe_model", lambda: tried.append("udpipe"))
        linker.load()
        assert linker.nlp == "<fr_core_news_sm>"
        assert tried == [("fr_core_news_sm",)]

    def test_udpipe_when_spacy_has_no_model(self, tried, monkeypatch):
        linker = ExampleLinker("lv")
        monkeypatch.setattr(linker, "_load_spacy_model", self._spacy(tried, {_SPACY_FALLBACK}))
        monkeypatch.setattr(linker, "_load_udpipe_model", lambda: "<udpipe lv>")
        linker.load()
        assert linker.nlp == "<udpipe lv>"
        assert tried == [("lv_core_news_sm",)]

    def test_multilingual_model_when_there_is_neither(self, tried, monkeypatch):
        linker = ExampleLinker("km")
        monkeypatch.setattr(linker, "_load_spacy_model", self._spacy(tried, {_SPACY_FALLBACK}))
        linker.load()   # UDPipe has no Khmer model, so nothing is fetched
        assert linker.nlp == f"<{_SPACY_FALLBACK}>"
        assert tried == [("km_core_news_sm",), (_SPACY_FALLBACK,)]


def test_udpipe_has_no_model_for_the_language():
    assert ExampleLinker("km")._load_udpipe_model() is None


def test_udpipe_download_failure_is_not_an_error(monkeypatch):
    def fail(code):
        raise OSError("no network")
    monkeypatch.setattr(linker_module.spacy_udpipe.utils, "get_path", fail)
    monkeypatch.setattr(linker_module.spacy_udpipe, "download", fail)
    linker = ExampleLinker("lv")
    assert linker._load_udpipe_model() is None and linker.model is None


def test_strip_arabic_marks():
    assert strip_arabic_marks("بِنْتٌ") == "بنت"
    assert strip_arabic_marks("كـــتاب") == "كتاب"      # tatweel
    assert strip_arabic_marks("plain text") == "plain text"


def test_form_variants():
    assert ExampleLinker("arb").form_variants("بِنْتٌ") == ["بِنْتٌ", "بنت"]
    assert ExampleLinker("ja").form_variants("～屋") == ["～屋", "屋"]
    assert ExampleLinker("ja").form_variants("発病+する") == ["発病+する", "発病する"]
    # The Japanese marks mean nothing elsewhere: 'C++' must not become 'C'
    assert ExampleLinker("en").form_variants("C++") == ["C++"]
    assert ExampleLinker("ja").form_variants("～") == ["～"]


def test_expand_candidates_longest_spelling_first():
    expanded = ExampleLinker("arb").expand_candidates([("s1", "أُمٌّ"), ("s2", "بِنْتٌ")])
    assert expanded == [("s2", "بِنْتٌ"), ("s1", "أُمٌّ"), ("s2", "بنت"), ("s1", "أم")]


def test_vocalized_lemma_is_found_in_unvocalized_example():
    """No model is needed: the lemma without its vowel marks is in the text."""
    linker = ExampleLinker("arb")
    assert linker.locate("هذه بنت صغيرة", [("s1", "بِنْتٌ")]) == ("s1", 4, 7)


def test_token_candidates_ignore_arabic_marks_and_take_the_norm():
    linker = ExampleLinker("arb")
    assert "بنت" in linker.token_candidates("بِنْتٌ", "")
    assert linker.token_candidates("よく", "よい", "良い") >= {"よく", "よい", "良い"}


def test_model_another_process_installed_is_not_downloaded_again(monkeypatch):
    """Two workers want the same model: the one that waited for the lock
    finds it installed and loads it."""
    downloaded = _fake_spacy(monkeypatch, set(), {"fi_core_news_sm"})
    downloaded.append("fi_core_news_sm-1.0")   # as the other process did meanwhile
    linker = ExampleLinker("fi")
    assert linker._load_spacy_model(["fi_core_news_sm"], []) == "<fi_core_news_sm>"
    assert downloaded == ["fi_core_news_sm-1.0"]


def test_marks_are_stripped_only_in_arabic_script():
    assert writes_arabic_script("arb") and writes_arabic_script("fa")
    assert writes_arabic_script("pa-Arab") and not writes_arabic_script("pa")
    assert ExampleLinker("en").form_variants("بِنْتٌ") == ["بِنْتٌ"]
    assert ExampleLinker("arb").form_variants("بِنْتٌ") == ["بِنْتٌ", "بنت"]


# Spans that crashed Step 1 ('ValueError: bad span'): the offsets must index
# the stored text, whatever lowercasing or the tokenizer did to it.

def _expanding_nlp(words: list[str]):
    """A stand-in for a UDPipe pipeline, which expands multi-word tokens:
    the doc's text is not the text it was given."""
    from spacy.tokens import Doc
    from spacy.vocab import Vocab
    return lambda text: Doc(Vocab(), words=words)


def _locate(linker, monkeypatch, text, form):
    monkeypatch.setattr(linker, "find_best_match", lambda t, c: ("s", form))
    found = linker.locate(text, [("s", form)])
    assert found is not None
    _sense, start, end = found
    assert 0 <= start < end <= len(text)
    return text[start:end]


def test_turkish_dotted_capital_i_does_not_shift_the_span(monkeypatch):
    """'İ'.lower() is two code points: offsets on the lowercased text were
    one too far (kenet, (10, 18) in a 17-character text)."""
    linker = ExampleLinker("tr")
    linker.nlp = spacy.blank("xx")
    assert _locate(linker, monkeypatch, "İş bulma acentesi", "acentesi") == "acentesi"
    assert _locate(linker, monkeypatch, "İş bulma acentesi", "İş") == "İş"


def test_galician_contraction_expanded_by_the_tokenizer(monkeypatch):
    """UDPipe splits 'dos' into 'de os': its token offsets index a longer
    text (Galnet, (20, 37) in a 35-character text)."""
    linker = ExampleLinker("gl")
    text = "a brusquidade dos seus antagonistas"
    linker.nlp = _expanding_nlp(["a", "brusquidade", "de", "os", "seus", "antagonistas"])
    assert _locate(linker, monkeypatch, text, "antagonista") == "antagonistas"


def test_arabic_clitics_expanded_by_the_tokenizer(monkeypatch):
    """tufs-ar, (19, 28) in 'يا جدتي، احكي لي قصة جديدة.'"""
    linker = ExampleLinker("arb")
    text = "يا جدتي، احكي لي قصة جديدة."
    linker.nlp = _expanding_nlp(["يا", "جدة", "ي", "،", "احكي", "ل", "ي", "قصة", "جديدة", "."])
    assert _locate(linker, monkeypatch, text, "جديد") == "جديدة"
