"""Step 4's machine-translation engines.

Argos Translate (cygnet_build/steps/04_translate.py) translates every
language it has a model for.  The languages it has none for are listed in
``cygnet_build/data/mt_models.toml``, each with an OPUS-MT model (a
Helsinki-NLP MarianMT model on Hugging Face) pinned to a commit; they are
translated with Hugging Face transformers on the CPU (:class:`OpusMtTranslator`).

An entry marked ``fallback = true`` is for a language Argos does
translate: its OPUS-MT model is tried only for a gloss Argos translates as
nothing (an empty string), and that gloss records the OPUS-MT model.

Each translation records the model that made it: ``argos-1``
(``mtg.MT_MODEL``) for Argos, :attr:`MtModel.name` for OPUS-MT, e.g.
``opus-mt-af-en@53646a6a13``.  As the name holds the revision, pinning a
new one has that language's glosses translated again.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

MODELS_FILE = Path(__file__).parent / 'data' / 'mt_models.toml'

ENGINE = 'opus-mt'
# What the translations' resource cites for each engine.
ARGOS_CITATION = ('Argos Translate (https://github.com/argosopentech/argos-translate), '
                  'with its OpenNMT/CTranslate2 models')
OPUS_MT_CITATION = ('Jörg Tiedemann and Santhosh Thottingal. 2020. OPUS-MT – Building open '
                    'translation services for the World. In Proceedings of the 22nd Annual '
                    'Conference of the European Association for Machine Translation, '
                    'pages 479–480, Lisboa, Portugal. European Association for Machine '
                    'Translation')


@dataclass(frozen=True)
class MtModel:
    """The OPUS-MT model of one language."""

    language: str
    model: str          # the Hugging Face repository
    revision: str       # its commit
    licence: str
    note: str = ''
    fallback: bool = False   # only for the glosses Argos translates as nothing

    @property
    def name(self) -> str:
        """The model as a translation records it: repository and revision."""
        return f'{self.model.split("/")[-1]}@{self.revision[:10]}'


def load_models(path: Path | str = MODELS_FILE) -> dict[str, MtModel]:
    """The OPUS-MT models by language, from mt_models.toml.

    Raises:
        ValueError: For an entry without a model, a full commit revision or
            a licence, or with a fallback that is not true or false.
    """
    data = tomllib.loads(Path(path).read_text(encoding='utf-8'))
    models = {}
    for language, entry in data.items():
        model, revision, licence = (entry.get(k) for k in ('model', 'revision', 'licence'))
        if not (isinstance(model, str) and model and isinstance(licence, str) and licence):
            raise ValueError(f'{path}: {language} needs a model and a licence')
        if not (isinstance(revision, str) and len(revision) == 40
                and all(c in '0123456789abcdef' for c in revision)):
            raise ValueError(f'{path}: {language}: revision must be a full commit hash')
        fallback = entry.get('fallback', False)
        if not isinstance(fallback, bool):
            raise ValueError(f'{path}: {language}: fallback must be true or false')
        models[language] = MtModel(language, model, revision, licence, entry.get('note', ''),
                                   fallback)
    return models


def primary(models: Mapping[str, MtModel]) -> dict[str, MtModel]:
    """The models of the languages Argos has none for (no fallbacks)."""
    return {language: m for language, m in models.items() if not m.fallback}


def model_names(models: Mapping[str, MtModel]) -> dict[str, str]:
    """Each language's model name (MtModel.name), of the languages OPUS-MT
    translates instead of Argos, for mtg.update_translations()."""
    return {language: m.name for language, m in primary(models).items()}


def fallback_names(models: Mapping[str, MtModel]) -> dict[str, str]:
    """Each language's fallback model name, for mtg.update_translations()."""
    return {language: m.name for language, m in models.items() if m.fallback}


def citation(models: Mapping[str, MtModel]) -> str:
    """What the translations' resource cites: Argos, and OPUS-MT for the
    languages it translates, with the models and their licences."""
    if not models:
        return f'Machine-translated with {ARGOS_CITATION}.'
    listed = '; '.join(f'{lang}: {m.model} ({m.licence})' for lang, m in sorted(models.items()))
    when = 'for the languages Argos has no model for'
    if any(m.fallback for m in models.values()):
        when += ', and for the glosses Argos translates as nothing,'
    return (f'Machine-translated with {ARGOS_CITATION}; and, {when} with OPUS-MT '
            f'({listed}): {OPUS_MT_CITATION}.')


TranslateOne = Callable[[str], str]


class OpusMtTranslator:
    """OPUS-MT models run by Hugging Face transformers on the CPU.

    *load* (replaced in tests) takes an MtModel and returns a function
    translating one text; by default it downloads the pinned revision
    (cached in the Hugging Face cache, ~/.cache/huggingface) and loads it.
    """

    def __init__(self, models: Mapping[str, MtModel],
                 load: Callable[[MtModel], TranslateOne] | None = None) -> None:
        self.models = dict(models)
        self._load = load or _load_marian
        self._loaded: dict[str, TranslateOne] = {}

    def for_language(self, language: str) -> TranslateOne | None:
        """A function translating *language* into English, or None if no
        model is listed for it (a fallback model included: see
        mtg.Translator.fallback_for()).  Raises if the model cannot be loaded."""
        m = self.models.get(language)
        if m is None:
            return None
        if m.name not in self._loaded:
            self._loaded[m.name] = self._load(m)
        return self._loaded[m.name]


def _load_marian(m: MtModel) -> TranslateOne:   # pragma: no cover (needs the model)
    """Load a MarianMT model at its pinned revision, for the CPU."""
    import torch
    from transformers import MarianMTModel, MarianTokenizer

    tokenizer = MarianTokenizer.from_pretrained(m.model, revision=m.revision)
    model = MarianMTModel.from_pretrained(m.model, revision=m.revision)
    model.eval()

    def translate(text: str) -> str:
        batch = tokenizer([text], return_tensors='pt', truncation=True)
        with torch.inference_mode():
            out = model.generate(**batch)   # the model's own settings (beams, max_length)
        return tokenizer.decode(out[0], skip_special_tokens=True)

    return translate


def transformers_version() -> str:
    """The installed transformers version ('' if none)."""
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version('transformers')
    except PackageNotFoundError:
        return ''
