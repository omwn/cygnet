"""Tests for example-sentence matching in cygnet_build.linker.ExampleLinker.

Covers _get_all_forms and _find_best_match across English and the
morphologically rich languages where tok2vec was previously disabled.
"""


import pytest
import spacy

from cygnet_build.linker import ExampleLinker, _spacy_candidates

_INSTALLED = set(spacy.util.get_installed_models())


def _lang_model_installed(lang: str) -> bool:
    """True if a language-specific (non-fallback) model is installed."""
    return any(m in _INSTALLED for m in _spacy_candidates(lang)[:-1])


# ---------------------------------------------------------------------------
# Helpers — build a minimal converter with NLP tools initialised
# ---------------------------------------------------------------------------

def _make_linker(lang: str) -> ExampleLinker:
    """Return a linker with NLP tools loaded for *lang*, no DB needed."""
    linker = ExampleLinker(lang)
    try:
        import nltk
        from nltk.stem import WordNetLemmatizer
        nltk.data.find('corpora/wordnet')
        linker.nltk_lemmatiser = WordNetLemmatizer()
    except (ImportError, LookupError):
        pass
    linker.nlp = linker._load_spacy_model(_spacy_candidates(lang), disable=["parser", "ner"])
    return linker


# ---------------------------------------------------------------------------
# English — baseline
# ---------------------------------------------------------------------------

class TestEnglishMatching:
    @pytest.fixture(scope="class")
    def conv(self):
        return _make_linker('en')

    def test_plural_noun(self, conv):
        sid, _ = conv.find_best_match("The dogs barked.", [("s1", "dog")])
        assert sid == "s1"

    def test_past_tense_verb(self, conv):
        sid, _ = conv.find_best_match("She ran quickly.", [("s1", "run")])
        assert sid == "s1"

    def test_gerund(self, conv):
        sid, _ = conv.find_best_match("He is running.", [("s1", "run")])
        assert sid == "s1"

    def test_no_match(self, conv):
        assert conv.find_best_match("The cat sat.", [("s1", "dog")]) == (None, None)


# ---------------------------------------------------------------------------
# Russian — morphological case/gender inflection
# ---------------------------------------------------------------------------

class TestRussianMatching:
    @pytest.fixture(scope="class")
    def conv(self):
        pytest.importorskip("spacy")
        if not _lang_model_installed("ru"):
            pytest.skip("ru spaCy model not installed")
        return _make_linker('ru')

    def test_genitive_month(self, conv):
        """'январь' should match genitive 'января'."""
        sid, form = conv.find_best_match(
            "Сегодня двадцать третье января.", [("s1", "январь")]
        )
        assert sid == "s1"

    def test_neuter_adjective(self, conv):
        """'большой' should match neuter 'большое'."""
        sid, form = conv.find_best_match(
            "В её комнате большое зеркало.", [("s1", "большой")]
        )
        assert sid == "s1"

    def test_plural_noun(self, conv):
        """'девочка' should match plural nominative 'Девочки'."""
        sid, form = conv.find_best_match(
            "Девочки любят конфеты.", [("s1", "девочка")]
        )
        assert sid == "s1"


# ---------------------------------------------------------------------------
# Slovenian — morphological case inflection
# ---------------------------------------------------------------------------

class TestSlovenianMatching:
    @pytest.fixture(scope="class")
    def conv(self):
        pytest.importorskip("spacy")
        if not _lang_model_installed("sl"):
            pytest.skip("sl spaCy model not installed")
        return _make_linker('sl')

    def test_locative_plural(self, conv):
        """'življenje' should match locative plural 'življenjih'."""
        sid, form = conv.find_best_match(
            "Vojne terjajo velikansko ceno v človeških življenjih.",
            [("s1", "življenje")],
        )
        assert sid == "s1"


# ---------------------------------------------------------------------------
# Portuguese — verb inflection
# ---------------------------------------------------------------------------

class TestPortugueseMatching:
    @pytest.fixture(scope="class")
    def conv(self):
        pytest.importorskip("spacy")
        if not _lang_model_installed("pt"):
            pytest.skip("pt spaCy model not installed")
        return _make_linker('pt')

    def test_gerund(self, conv):
        """'respirar' should match gerund 'respirando'."""
        sid, form = conv.find_best_match(
            "O paciente está respirando.", [("s1", "respirar")]
        )
        assert sid == "s1"

    def test_feminine_plural_adjective(self, conv):
        """'último' should match feminine plural 'últimas'."""
        sid, form = conv.find_best_match(
            "As suas últimas palavras.", [("s1", "último")]
        )
        assert sid == "s1"


# ---------------------------------------------------------------------------
# Korean — stem-based matching via morpheme split
# ---------------------------------------------------------------------------

class TestKoreanMatching:
    @pytest.fixture(scope="class")
    def conv(self):
        pytest.importorskip("spacy")
        if not _lang_model_installed("ko"):
            pytest.skip("ko spaCy model not installed")
        return _make_linker('ko')

    def test_adnominal_adjective(self, conv):
        """'크다' (big) should match adnominal form '큰' via shared stem '크'."""
        sid, form = conv.find_best_match(
            "서울에서 제일 큰 서점이 어디에요?", [("s1", "크다")]
        )
        assert sid == "s1"

    def test_verb_sells(self, conv):
        """'팔다' (to sell) should match conjugated '파는'."""
        sid, form = conv.find_best_match(
            "그 백화점에서 파는 음식은 다 신선해요.", [("s1", "팔다")]
        )
        assert sid == "s1"


# ---------------------------------------------------------------------------
# Latvian — no spaCy model: lemmas come from the UDPipe model
# ---------------------------------------------------------------------------

class TestLatvianMatching:
    @pytest.fixture(scope="class")
    def conv(self):
        from spacy_udpipe.utils import get_path
        try:
            get_path("lv")
        except Exception:  # noqa: BLE001  (spacy-udpipe raises a bare Exception)
            pytest.skip("lv UDPipe model not downloaded")
        linker = ExampleLinker("lv")
        linker.nlp = linker._load_udpipe_model()
        return linker

    def test_model_is_udpipe(self, conv):
        assert conv.model.startswith("udpipe:latvian")

    def test_dative_plural_noun(self, conv):
        # suņiem (dat. pl.) -> suns
        located = conv.locate("Viņš lasīja grāmatas par suņiem.", [("s1", "suns")])
        assert located == ("s1", 25, 31)

    def test_past_tense_verb(self, conv):
        # lasīja (past) -> lasīt
        sid, form = conv.find_best_match("Viņš lasīja grāmatas par suņiem.", [("s1", "lasīt")])
        assert sid == "s1" and form == "lasīja"


# ---------------------------------------------------------------------------
# Japanese — Sudachi (through spaCy's model): normalised forms, lemma marks
# ---------------------------------------------------------------------------

class TestJapaneseMatching:
    @pytest.fixture(scope="class")
    def conv(self):
        if not _lang_model_installed("ja"):
            pytest.skip("ja spaCy model not installed")
        try:
            return _make_linker("ja")
        except RuntimeError:
            pytest.skip("ja spaCy model could not be loaded (sudachipy missing?)")

    def test_normalised_form_joins_spelling_variants(self, conv):
        # いい and よく are both 良い to Sudachi
        sid, form = conv.find_best_match("この 映画は あまり よくなかったです。", [("s1", "いい")])
        assert sid == "s1" and form == "よく"

    def test_polite_form_lemma(self, conv):
        sid, _form = conv.find_best_match("足が 痛いので、 もう 走りません。", [("s1", "走ります")])
        assert sid == "s1"

    def test_affix_mark_is_not_part_of_the_word(self, conv):
        assert conv.locate("わたしは 本屋へ 行きます。", [("s1", "～屋")]) == ("s1", 5, 7)

    def test_light_verb_compound(self, conv):
        located = conv.locate("彼女は先週発病する", [("s1", "発病+する")])
        assert located is not None and located[0] == "s1"


# ---------------------------------------------------------------------------
# Batched parsing — _prefetch_docs must cover every doc matching needs
# ---------------------------------------------------------------------------

class TestPrefetchDocs:
    @pytest.fixture(scope="class")
    def conv(self):
        return _make_linker('en')

    @pytest.mark.parametrize("text,candidates", [
        # Substring match inside a longer token: needs the lowercased doc.
        ("The dogs barked loudly.", [("s1", "dog")]),
        # No string match: needs the text's doc and the candidates' forms.
        ("She ran quickly.", [("s1", "run"), ("s2", "sprint")]),
        ("They were giving up.", [("s1", "give up")]),
    ])
    def test_no_parsing_after_prefetch(self, conv, text, candidates):
        conv.doc_cache.clear()
        conv.form_cache.clear()
        conv.prefetch_docs([(text, candidates)])
        nlp = conv.nlp

        def fail(text):
            raise AssertionError(f"parsed outside the batch: {text!r}")

        conv.nlp = fail
        try:
            _sense, form = conv.find_best_match(text, candidates)
            start = text.lower().find(form.lower())
            conv.expand_to_token_boundaries(text.lower(), start, start + len(form))
        finally:
            conv.nlp = nlp
            conv.prefetched_docs = {}
