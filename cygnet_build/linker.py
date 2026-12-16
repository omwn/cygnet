"""Locating a sense's word in an example sentence.

The matcher for annotating examples: cheap string
matching first, then spaCy (lemmas, inflections via pyinflect, NLTK's
WordNet lemmatizer for English) for the rest, with the docs of a batch of
examples parsed in one nlp.pipe() call.  Used by the per-source cleaner to
decide which Sense a synset-level Example belongs to and where its word
sits (note="offsets=...").

The pipeline is chosen by language (ExampleLinker.load()): spaCy's own
model for the language; if it has none, a UDPipe model (Universal
Dependencies 2.5, through spacy-udpipe), which lemmatizes many languages
spaCy does not; and if there is none of either, spaCy's multilingual
model, which tokenizes but gives no lemmas.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import re
import sys
import tempfile
import unicodedata
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path

import langcodes
import nltk
import pyinflect  # noqa: F401  (registers the token._.inflect extension)
import spacy
import spacy_udpipe
from nltk.stem import WordNetLemmatizer
from spacy_udpipe.utils import LANGUAGES as UDPIPE_MODELS

from cygnet_build.multilex import base_language

logger = logging.getLogger(__name__)

# spaCy docs kept by ExampleLinker.get_doc.
DOC_CACHE_SIZE = 4096
# Examples whose spaCy docs are parsed together in one nlp.pipe() batch:
# batching gives the same docs as one nlp() call each, 4-12 times faster.
EXAMPLE_BATCH_SIZE = 1000
# Characters that end a token, for deciding whether a match needs spaCy.
TOKEN_BOUNDARIES = frozenset(' .,!?;:"\'()[]{}-\u2014\u2013\n\t/\\')
# Words of a multi-word form that need not match the example.
FUNCTION_WORDS = frozenset({'a', 'an', 'the', 'of', 'in', 'on', 'at', 'to', 'for',
                            'with', 'by', 'from'})


# Arabic-script marks a writer may leave out: short vowels and the other
# harakat, Quranic annotation signs, the superscript alef and the tatweel.
_ARABIC_MARKS = re.compile('[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]')
# What Japanese wordnets write around a lemma: the wave dash of an affix
# ('～屋') and the plus of a light-verb compound ('発病+する').
_JAPANESE_AFFIX_MARKS = '～〜~'


def strip_arabic_marks(text: str) -> str:
    """Remove the optional marks of Arabic script (vowels, tatweel).

    A wordnet gives its lemmas fully vocalized ('بِنْتٌ') and its examples
    are mostly unvocalized ('البنت'), so they are compared without the marks.

    Args:
        text: Any text.

    Returns:
        The text without the marks; unchanged if it has none.
    """
    return _ARABIC_MARKS.sub('', text)


def _with_unmarked(forms: set[str], arabic: bool) -> set[str]:
    """Drop empty forms, and in Arabic script add each form without its marks."""
    if arabic:
        forms |= {strip_arabic_marks(form) for form in forms}
    forms.discard('')
    return forms


def writes_arabic_script(lang: str) -> bool:
    """Whether a language is written in Arabic script ('arb', 'fa', 'pa-Arab').

    Args:
        lang: A BCP 47 language tag.

    Returns:
        True for Arabic script, and for a tag langcodes cannot read.
    """
    try:
        return langcodes.Language.get(lang).maximize().script == 'Arab'
    except (ValueError, LookupError):
        return True


@functools.cache
def _published_models() -> dict:
    """spaCy's table of published models and versions, fetched once.

    Raises:
        Exception: The table could not be fetched (e.g. offline); the
            failure is not cached.
    """
    from spacy.cli.download import get_compatibility
    return get_compatibility()


def at_token_boundaries(text: str, start: int, end: int) -> bool:
    """True if text[start:end] begins and ends at a token boundary.

    Args:
        text: The text
        start: Start offset of the span
        end: End offset of the span

    Returns:
        Whether the span needs no expansion to whole tokens
    """
    return ((start == 0 or text[start - 1] in TOKEN_BOUNDARIES)
            and (end >= len(text) or text[end] in TOKEN_BOUNDARIES))


def lowered_with_index(text: str) -> tuple[str, list[int]]:
    """*text* lowercased, and for each code point of the result the index in
    *text* of the code point it comes from.

    Lowercasing can change a string's length: 'İ' (U+0130) becomes 'i' plus
    a combining dot, so 'İş'.lower() has three code points.  An offset found
    in the lowercased text must go through the index to be one of *text*.

    Args:
        text: Any text.

    Returns:
        (lowered, index), len(index) == len(lowered).
    """
    lowered = text.lower()
    if len(lowered) == len(text):
        return lowered, list(range(len(text)))
    pieces: list[str] = []
    index: list[int] = []
    for i, char in enumerate(text):
        low = char.lower()
        pieces.append(low)
        index.extend([i] * len(low))
    return ''.join(pieces), index


def find_ignoring_case(text: str, word: str) -> tuple[int, int] | None:
    """Where *word* first occurs in *text*, case ignored, as offsets into
    *text* itself.

    Args:
        text: The text to search.
        word: The word (any case).

    Returns:
        (start, end) in code points of *text*, end exclusive, covering every
        character of *text* the match touches; None if there is no match.
    """
    target = word.lower()
    if not target:
        return None
    lowered, index = lowered_with_index(text)
    at = lowered.find(target)
    if at == -1:
        return None
    return index[at], index[at + len(target) - 1] + 1


def _is_word_char(char: str) -> bool:
    """A letter, digit or combining mark: part of a word, for widening a
    match where no tokenization of the text is at hand."""
    return unicodedata.category(char)[0] in 'LMN'


def expand_to_word(text: str, start: int, end: int) -> tuple[int, int]:
    """Widen text[start:end] over the letters, digits and marks around it.

    Args:
        text: The text.
        start: Start of the span.
        end: End of the span (exclusive).

    Returns:
        The widened span, within the text.
    """
    while start > 0 and _is_word_char(text[start - 1]):
        start -= 1
    while end < len(text) and _is_word_char(text[end]):
        end += 1
    return start, end


def _doc_text(text: str) -> str:
    """The text whose spaCy doc gives a text's token boundaries: the text
    lowercased, unless lowercasing changes its length."""
    lowered = text.lower()
    return lowered if len(lowered) == len(text) else text


# Languages where spaCy's primary small model uses the 'web' corpus rather
# than 'news'.  All other languages follow {lang}_core_news_sm.
_SPACY_WEB_LANGS = {'en', 'zh'}
_SPACY_FALLBACK = 'xx_sent_ud_sm'


@contextlib.contextmanager
def _download_lock() -> Iterator[None]:
    """Let one process at a time download and install a model.

    Sources are cleaned in parallel (Step 1), and two workers may want
    the same model: a second install of a wheel, or a read of a half
    downloaded UDPipe file, must not happen.  The lock is a file lock,
    held across processes; where there is no fcntl (Windows) nothing is
    locked.
    """
    try:
        import fcntl
    except ImportError:
        yield
        return
    with open(Path(tempfile.gettempdir()) / 'cygnet-model-download.lock', 'w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _spacy_candidates(lang: str) -> list[str]:
    """Return spaCy model names to try for *lang*, most-preferred first.

    Order: web model (en/zh only) → news model → multilingual fallback.
    """
    lang = base_language(lang)
    candidates: list[str] = []
    if lang in _SPACY_WEB_LANGS:
        candidates.append(f'{lang}_core_web_sm')
    candidates.append(f'{lang}_core_news_sm')
    candidates.append(_SPACY_FALLBACK)
    return candidates


class ExampleLinker:
    """Finds the word of a sense in an example sentence.

    Attributes:
        language: The language code the pipeline is chosen for.
        nlp: The spaCy pipeline, once load() has run.
        model: The model the pipeline runs: a spaCy model's name, or
            'udpipe:<model file>'.
        nltk_lemmatizer: NLTK's WordNet lemmatizer (English data), or None.
    """

    def __init__(self, language: str) -> None:
        self.language = language
        self.model_language = base_language(language)
        self.arabic_script = writes_arabic_script(language)
        self.nlp = None
        self.model: str | None = None
        self.nltk_lemmatizer = None
        # spaCy documents, most recently used last.  Bounded: a doc holds its
        # tensors, and an unbounded cache of every example text took about
        # 1 GB for plWordNet, though each text is only reused within one call.
        self.doc_cache: OrderedDict[str, spacy.tokens.Doc] = OrderedDict()
        # Docs parsed in advance for the current batch of examples
        self.prefetched_docs: dict[str, spacy.tokens.Doc] = {}
        self.form_cache: dict[str, set[str]] = {}  # morphological forms cache
        self.nltk_cache: dict[str, frozenset[str]] = {}  # NLTK lemmas per token

    def locate(self, text: str, candidates: list[tuple[str, str]],
               ) -> tuple[str, int, int] | None:
        """The sense whose word *text* contains, and the word's span.

        Args:
            text: The example sentence, as it will be written.
            candidates: (sense id, written form) pairs to look for.

        Returns:
            (sense id, start, end) with the span widened to whole tokens, or
            None if no candidate is found in the text.  The offsets index
            *text* itself (code points, end exclusive), whatever lowercasing
            or the tokenizer did to find the word.
        """
        sense_id, wordform = self.find_best_match(text, candidates)
        if not sense_id:
            return None
        found = find_ignoring_case(text, wordform)
        if found is None:
            return None
        start, end = self.expand_to_token_boundaries(text, *found)
        if not 0 <= start < end <= len(text):
            return None
        return sense_id, start, end

    def form_variants(self, form: str) -> list[str]:
        """The spellings of a written form to look for in an example.

        The form itself; in Arabic script without its vowel marks; and for Japanese
        without the wave dash of an affix ('～屋' -> '屋') and the plus of a
        light-verb compound ('発病+する' -> '発病する').

        Args:
            form: A written form of the sense's word.

        Returns:
            The distinct non-empty spellings, the form itself first.
        """
        variants = [form, strip_arabic_marks(form)] if self.arabic_script else [form]
        if self.model_language == 'ja':
            variants.append(form.strip(_JAPANESE_AFFIX_MARKS).replace('+', ''))
        return list(dict.fromkeys(v for v in variants if v.strip()))

    def expand_candidates(self, candidates: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """Candidates with every spelling of each form (form_variants()),
        longest first, so that a longer match is preferred.

        Args:
            candidates: (sense id, written form) pairs.

        Returns:
            (sense id, spelling) pairs.
        """
        expanded = [(sense_id, variant) for sense_id, form in candidates
                    for variant in self.form_variants(form)]
        return sorted(expanded, key=lambda x: len(x[1]), reverse=True)

    def _load_spacy_model(self, candidates: list[str], disable: list[str]):
        """Load the best available spaCy model from *candidates*.

        Installed models are tried before one that must be downloaded, but
        the multilingual fallback always comes last: an installed fallback
        must not stand in for a language model that is only not downloaded
        yet.  A candidate spaCy has no model by that name for is passed
        over.  For each of the others:
        - OSError  → could not be downloaded or loaded; try the next.
        - ImportError → model's language dependency is missing (e.g. pymorphy3
          for Russian, sudachipy for Japanese); skip to the next candidate and
          log a hint about which optional extra to install.

        Raises:
            RuntimeError: None of the candidates could be loaded.
        """
        import shutil
        import subprocess

        from spacy.cli.download import get_version

        installed = set(spacy.util.get_installed_models())

        def _download_and_load(name: str):
            with _download_lock():
                try:   # another process may have installed it meanwhile
                    return spacy.load(name, disable=disable)
                except OSError:
                    return _download(name)

        def _download(name: str):
            logger.info(f"  Downloading spaCy model '{name}'...")
            try:
                version = get_version(name, _published_models())
                wheel_url = (
                    f"https://github.com/explosion/spacy-models/releases/download/"
                    f"{name}-{version}/{name}-{version}-py3-none-any.whl"
                )
                runner = ['uv', 'pip'] if shutil.which('uv') else [sys.executable, '-m', 'pip']
                subprocess.run(
                    [*runner, 'install', wheel_url],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                return spacy.load(name, disable=disable)
            except (Exception, SystemExit) as exc:
                raise OSError(f"Could not download/load '{name}'") from exc

        # Stable sort: the fallback last, and before it the installed first.
        ordered = sorted(candidates, key=lambda m: (m == _SPACY_FALLBACK, m not in installed))
        if any(m not in installed for m in ordered):
            try:
                published = set(_published_models())
            except (Exception, SystemExit):  # noqa: BLE001  (offline: only the installed are usable)
                published = set()
            ordered = [m for m in ordered if m in installed or m in published]

        for model_name in ordered:
            logger.info(f"  Loading spaCy model '{model_name}'...")
            try:
                nlp = spacy.load(model_name, disable=disable) \
                      if model_name in installed else _download_and_load(model_name)
                self.model = model_name
                return nlp
            except ImportError as exc:
                logger.warning(
                    f"  Skipping '{model_name}': missing language dependency "
                    f"({exc}).  Install the relevant extra, e.g. "
                    f"`uv pip install \"cygnet[{self.language}]\"`."
                )
            except OSError:
                logger.warning(f"  Could not load '{model_name}', trying next candidate.")

        raise RuntimeError(f"No usable spaCy model found for language '{self.language}'.")

    def _load_udpipe_model(self):
        """Load the UDPipe model for the language as a spaCy pipeline.

        The model (Universal Dependencies 2.5) is downloaded on first use.

        Returns:
            The pipeline, or None if UDPipe has no model for the language
            or it could not be downloaded or loaded.
        """
        code = self.model_language
        if code not in UDPIPE_MODELS:
            return None
        logger.info(f"  Loading UDPipe model '{UDPIPE_MODELS[code]}'...")
        try:
            with _download_lock():
                try:
                    path = spacy_udpipe.utils.get_path(code)
                except Exception:  # noqa: BLE001  (spacy-udpipe raises a bare Exception)
                    spacy_udpipe.download(code)
                    path = spacy_udpipe.utils.get_path(code)
            try:
                nlp = spacy_udpipe.load(code)
            except ImportError:
                # spaCy has no language class for the code: use the generic one
                nlp = spacy_udpipe.load_from_path('xx', path)
        except Exception as exc:  # noqa: BLE001  (any failure means the next fallback)
            logger.warning(f"  Could not load the UDPipe model for '{code}': {exc}")
            return None
        self.model = f'udpipe:{UDPIPE_MODELS[code]}'
        return nlp

    def load(self):
        """Initialize spaCy and NLTK tools for example processing.

        The pipeline is spaCy's model for the language; failing that, the
        UDPipe model for it; failing that, spaCy's multilingual model.
        """
        logger.info(f"\nInitializing NLP tools for language '{self.language}'...")

        # Select and load a spaCy model using the candidate priority list.
        # Keep tok2vec so morphologizer can assign features the lemmatizer needs
        # (disabling it silently breaks lemmatisation for morphologically rich
        # languages such as Russian, Slovenian, and Portuguese).
        #
        # Some language models require extra pip packages (e.g. pymorphy3 for
        # Russian, sudachipy for Japanese).  If a candidate raises ImportError
        # we log a warning and try the next candidate rather than crashing.
        # Install the relevant extras with e.g. `uv pip install "cygnet[ru]"`.
        disable = ["parser", "ner"]
        candidates = _spacy_candidates(self.language)
        try:
            self.nlp = self._load_spacy_model(candidates[:-1], disable)
        except RuntimeError:
            self.nlp = self._load_udpipe_model() or self._load_spacy_model(candidates[-1:], disable)

        # Initialize NLTK lemmatizer
        logger.info("  Loading NLTK WordNet lemmatizer...")
        self.nltk_lemmatizer = WordNetLemmatizer()
        try:
            nltk.data.find('corpora/wordnet')
        except LookupError:
            logger.info("  Downloading NLTK wordnet data...")
            nltk.download('wordnet')

        logger.info("  NLP tools initialized successfully")

    def get_doc(self, text: str):
        """Get spaCy doc with caching."""
        doc = self.prefetched_docs.get(text)
        if doc is not None:
            return doc
        doc = self.doc_cache.get(text)
        if doc is None:
            doc = self.doc_cache[text] = self.nlp(text)
            if len(self.doc_cache) > DOC_CACHE_SIZE:
                self.doc_cache.popitem(last=False)
        else:
            self.doc_cache.move_to_end(text)
        return doc


    def get_all_forms(self, word: str) -> set[str]:
        """
        Get all possible morphological forms/lemmas of a word.
        Uses spaCy, NLTK, and pyinflect for comprehensive coverage.
        """
        word_lower = word.lower()
        if word_lower in self.form_cache:
            return self.form_cache[word_lower]

        forms = set()
        forms.add(word_lower)

        # Strip leading/trailing hyphens (e.g. Turkish verb stems like "yaz-",
        # Arabic broken plurals like "-kātib").  Add the stripped form and recurse
        # so it also gets spaCy/NLTK expansion, but only one level deep.
        stripped = word_lower.strip('-')
        if stripped and stripped != word_lower:
            forms.add(stripped)
            if stripped not in self.form_cache:
                # Temporarily mark to avoid infinite recursion
                self.form_cache[stripped] = set()
                self.form_cache[stripped] = self.get_all_forms(stripped)
            forms |= self.form_cache[stripped]

        # Get spaCy doc (cached)
        doc = self.get_doc(word_lower)
        if len(doc) > 0:
            token = doc[0]

            # 1. spaCy lemmatization.  Some models (e.g. Korean) output
            # morpheme-split lemmas like "크+다"; add the collapsed form and
            # the leading stem so that "크+다" and "크+ㄴ" can match via "크".
            # Some multilingual models return "" as the lemma — skip these.
            lemma = token.lemma_
            if lemma:
                forms.add(lemma)
            # The normalized form: for Japanese, Sudachi's, which is one
            # spelling for the kanji and kana variants of a word.
            if token.norm_:
                forms.add(token.norm_.lower())
            if '+' in lemma:
                forms.add(lemma.replace('+', ''))
                forms.add(lemma.split('+')[0])

            # 2. pyinflect - generate various inflections
            for pos_tag in ['VB', 'VBD', 'VBG', 'VBN', 'VBP', 'VBZ',  # Verbs
                            'NN', 'NNS',  # Nouns
                            'JJ', 'JJR', 'JJS',  # Adjectives
                            'RB', 'RBR', 'RBS']:  # Adverbs
                inflection = token._.inflect(pos_tag)
                if inflection:
                    forms.add(inflection.lower())

        # 3. NLTK WordNet lemmatization (all POS)
        if self.nltk_lemmatizer is not None:
            for pos in ['n', 'v', 'a', 'r']:
                lemma = self.nltk_lemmatizer.lemmatize(word_lower, pos=pos)
                forms.add(lemma)

        self.form_cache[word_lower] = _with_unmarked(forms, self.arabic_script)
        return forms

    def token_candidates(self, token_lower: str, token_lemma: str, token_norm: str = '') -> set[str]:
        """Build the set of normalised forms for a single spaCy token.

        Handles empty lemmas (multilingual fallback model), Korean morpheme-split
        lemmas, and NLTK lemmatisation as a fallback for morphologically rich forms.
        The token's normalized form (Sudachi's, for Japanese) is one more
        form, and in Arabic script every form also counts without its vowel marks.
        """
        candidates = {token_lower}
        if token_norm:
            candidates.add(token_norm)
        if token_lemma:
            candidates.add(token_lemma)
            if '+' in token_lemma:
                candidates.add(token_lemma.replace('+', ''))
                candidates.add(token_lemma.split('+')[0])
        if self.nltk_lemmatizer is not None:
            if token_lower not in self.nltk_cache:
                self.nltk_cache[token_lower] = frozenset(
                    self.nltk_lemmatizer.lemmatize(token_lower, pos=p)
                    for p in ['n', 'v', 'a', 'r']
                )
            candidates |= self.nltk_cache[token_lower]
        return _with_unmarked(candidates, self.arabic_script)

    def match_single_word(self, wordform: str, text: str) -> str | None:
        """Match a single word using morphological form matching."""
        wordform_forms = self.get_all_forms(wordform)
        doc = self.get_doc(text)
        for token in doc:
            token_lower = token.text.lower()
            if self.token_candidates(token_lower, token.lemma_.lower(), token.norm_.lower()) & wordform_forms:
                return token_lower
        return None

    def match_multi_word(self, form_words: list[str], text: str) -> str | None:
        """Match a multi-word expression using morphological form matching."""
        # Get all forms for content words in the MWE
        content_word_forms = []
        for word in form_words:
            word_lower = word.lower()
            if word_lower not in FUNCTION_WORDS:
                forms = self.get_all_forms(word_lower)
                content_word_forms.append(forms)

        # Look for matching sequences in the document
        doc = self.get_doc(text)
        tokens = list(doc)

        for i in range(len(tokens)):
            # Try to match starting from position i
            content_match_idx = 0
            matched_token_indices = []

            for j in range(i, min(i + len(form_words) + 2, len(tokens))):
                if content_match_idx >= len(content_word_forms):
                    break

                token = tokens[j]
                target_forms = content_word_forms[content_match_idx]

                token_lower = token.text.lower()
                if self.token_candidates(token_lower, token.lemma_.lower(), token.norm_.lower()) & target_forms:
                    matched_token_indices.append(j)
                    content_match_idx += 1

            # If we matched all content words
            if content_match_idx == len(content_word_forms):
                # Extract the span from first to last matched token
                start_idx = matched_token_indices[0]
                end_idx = matched_token_indices[-1]

                start_token = tokens[start_idx]
                end_token = tokens[end_idx]

                # The span's words as the doc has them: a doc whose text is
                # not the text (UDPipe's multi-word tokens) has offsets of
                # its own text, and locate() searches for these words
                start_pos = start_token.idx
                end_pos = end_token.idx + len(end_token.text)

                return doc.text[start_pos:end_pos].lower()

        return None

    def find_best_match(self, text: str, candidates: list[tuple[str, str]]) -> tuple[str | None, str | None]:
        """
        Find the best matching wordform in the text.

        Args:
            text: The example text to search in
            candidates: List of (sense_id, wordform) tuples

        Returns:
            Tuple of (sense_id, matched_wordform) or (None, None) if no match
        """
        # Every spelling of each form, longest first to prefer longer matches
        candidates_sorted = self.expand_candidates(candidates)
        match = self.cheap_match(text.lower(), candidates_sorted)
        if match is not None:
            return match

        # Strategy 3: Try morphological matching with spaCy (EXPENSIVE)
        for sense_id, form in candidates_sorted:
            form_words = form.split()

            if len(form_words) == 1:
                # Single word matching
                result = self.match_single_word(form, text)
                if result:
                    return sense_id, result
            else:
                # Multi-word expression matching
                result = self.match_multi_word(form_words, text)
                if result:
                    return sense_id, result

        return None, None

    def cheap_match(self, text_lower: str, candidates_sorted: list[tuple[str, str]]
                     ) -> tuple[str, str] | None:
        """Match a candidate by string comparison alone, without spaCy.

        Args:
            text_lower: The lowercased example text
            candidates_sorted: (sense_id, wordform) pairs, longest form first

        Returns:
            (sense_id, wordform) of the first match, or None
        """
        # Strategy 1: Try exact match first (CHEAP - no NLP processing)
        for sense_id, form in candidates_sorted:
            if form.lower() in text_lower:
                return sense_id, form

        # Strategy 2: Try simple lowercase token matching (CHEAP - just splitting)
        text_tokens = set(text_lower.split())
        for sense_id, form in candidates_sorted:
            form_words = form.lower().split()

            if len(form_words) == 1:
                # Single word - check if it's in the token set
                if form_words[0] in text_tokens:
                    return sense_id, form
            else:
                # Multi-word - check if all words are present
                if all(word in text_tokens for word in form_words):
                    # Do a more precise check to ensure they're reasonably close
                    text_words = text_lower.split()
                    for i in range(len(text_words)):
                        match_count = 0
                        for j in range(i, min(i + len(form_words) + 2, len(text_words))):
                            if match_count < len(form_words) and text_words[j] == form_words[match_count]:
                                match_count += 1
                        if match_count == len(form_words):
                            return sense_id, form
        return None

    def expand_to_token_boundaries(self, text: str, match_start: int, match_end: int) -> tuple[int, int]:
        """Expand a match in *text* to whole tokens.

        The tokens are those of the doc of the lowercased text (of *text*
        itself if lowercasing changes its length, see lowered_with_index()).
        A doc whose text is not the text it was made from is not used: a
        UDPipe pipeline expands a multi-word token ('dos' to 'de os'), and
        its token offsets then index a longer string.  The match is then
        widened over the word characters around it (expand_to_word()).

        Args:
            text: The text.
            match_start: Start of the match in *text*.
            match_end: End of the match (exclusive).

        Returns:
            The span, as offsets into *text*.
        """
        # Stage 1: Check if already at boundaries (CHEAP)
        if at_token_boundaries(text, match_start, match_end):
            return match_start, match_end

        # Stage 2: Use spaCy to find actual token boundaries (EXPENSIVE)
        doc_text = _doc_text(text)
        doc = self.get_doc(doc_text)
        if doc.text != doc_text:
            return expand_to_word(text, match_start, match_end)

        # Find tokens that overlap with our match
        overlapping_tokens = []
        for token in doc:
            token_start = token.idx
            token_end = token.idx + len(token.text)

            # Check if token overlaps with match range
            if not (token_end <= match_start or token_start >= match_end):
                overlapping_tokens.append(token)

        if not overlapping_tokens:
            return match_start, match_end

        # Expand to full span of all overlapping tokens
        new_start = overlapping_tokens[0].idx
        last_token = overlapping_tokens[-1]
        new_end = last_token.idx + len(last_token.text)

        return new_start, new_end

    def prefetch_docs(self,
                       batch: list[tuple[str, list[tuple[str, str]] | None]]) -> None:
        """Parse in one nlp.pipe() batch the docs these examples will need.

        Mirrors find_best_match and expand_to_token_boundaries: if a cheap
        match lies on token boundaries no doc is needed; if it does not, the
        doc of the lowercased text is; if there is no cheap match, the docs
        of the text and the candidate words are. (A spaCy match is a whole
        token, so it rarely needs the lowercased text too.) Any doc missed
        here is parsed on demand, so this only affects speed.

        Args:
            batch: (example text, its candidates) pairs
        """
        needed: dict[str, None] = {}  # insertion-ordered set
        for text, candidates in batch:
            if not candidates:
                continue
            candidates_sorted = self.expand_candidates(candidates)
            match = self.cheap_match(text.lower(), candidates_sorted)
            if match is not None:
                found = find_ignoring_case(text, match[1])
                if found is not None and not at_token_boundaries(text, *found):
                    needed[_doc_text(text)] = None
                continue
            needed[text] = None
            for _sense_id, form in candidates_sorted:
                form_words = form.split()
                if len(form_words) == 1:
                    words = [form.lower()]
                else:
                    words = [w.lower() for w in form_words
                             if w.lower() not in FUNCTION_WORDS]
                for word in words:
                    for w in (word, word.strip('-')):
                        if w and w not in self.form_cache:
                            needed[w] = None
        texts = [t for t in needed if t not in self.doc_cache]
        self.prefetched_docs = dict(zip(texts, self.nlp.pipe(texts, batch_size=256)))
