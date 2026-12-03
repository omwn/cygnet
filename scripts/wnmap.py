"""Draw 'Wordnets in YEAR' world maps.

Each country is coloured by the wordnet of its main language: of its
official languages (CLDR, via babel) that have a wordnet, the one most
people speak.  Two overlays:

  - dots: a lingua franca is official: English, French, Portuguese or
    Spanish in an African or Asian country, or Russian anywhere but Russia;
    the dots have the colour of that language's wordnet, and the fill shows
    the country's own languages
  - hatching: a second official language, spoken by at least
    SECOND_SHARE % of people, has a wordnet; the lines have its colour, or
    are dark if it is in the same class as the fill

The classes come from a Cygnet database (concepts with a word in each
language) or, for the years before Cygnet, from the lists in HAND.  Ancient
languages are left out.  The country shapes (Natural Earth 1:50m) are
downloaded to bin/maps/ on first use.

Usage:
    uv run --extra maps python scripts/wnmap.py YEAR OUT.png [CYGNET_DB]

Set WNMAP_TITLE=0 to leave out the title (e.g. for slides).
"""

import os
import sqlite3
import sys
import urllib.request
from pathlib import Path

import langcodes
from babel.languages import get_territory_language_info

SHAPES_URL = ('https://naciscdn.org/naturalearth/50m/cultural/'
              'ne_50m_admin_0_countries.zip')
SHAPES = Path(__file__).parent.parent / 'bin' / 'maps' / 'ne_50m_admin_0_countries.zip'

# Classes, best first, and their colours (ColorBrewer Greens for open
# wordnets, light = small; one colour each for research-only and non-free)
CLASSES = {
    'Free L': '#006d2c',
    'Free M': '#31a354',
    'Free S': '#74c476',
    'Basic vocab.': '#c7e9c0',
    'Research only': '#6baed6',
    'Non-free': '#fd8d3c',
}
NO_WORDNET = '#eeeeee'
# Hatching for a second official language in the same class as the fill
SAME_CLASS_HATCH = '#222222'
RANK = {name: i for i, name in enumerate(CLASSES)}

# Size classes for open wordnets, by concepts with a word in the language
SIZES = [('Free L', 50_000), ('Free M', 10_000), ('Free S', 1_000),
         ('Basic vocab.', 0)]

# Languages whose wordnets exist but are not open (restricted table of the
# GWC 2027 Cygnet paper); used for the Cygnet years
RESTRICTED = {'ko', 'hi', 'bn', 'mr', 'gu', 'ta', 'te', 'kn', 'ml', 'pa', 'or',
              'as', 'ks', 'kok', 'ne', 'mni', 'brx', 'sa', 'vi', 'fa', 'ha', 'km',
              'mk', 'sr', 'gn', 'mns', 'skr', 'aeb', 'fil', 'de'}
# Ancient languages and the multilingual lexicon have no country
NO_COUNTRY = {'la', 'grc', 'cop', 'kaw', 'sga', 'mul'}

OFFICIAL = {'official', 'de_facto_official', 'official_regional'}
# Official languages shown as a lingua franca (dots) on these continents;
# Russian is shown as one everywhere but Russia
LINGUA_FRANCA = {'en', 'fr', 'pt', 'es'}
FRANCA_CONTINENTS = {'Africa', 'Asia'}
# A second official language must be spoken by this share to be hatched
SECOND_SHARE = 20

# Years before Cygnet, kept by hand (ISO 639-1 codes)
HAND = {
    2008: {
        'Free L': ['en'], 'Free S': ['he', 'ar'],
        'Research only': ['zh', 'nl', 'es', 'ko', 'et', 'it', 'ro', 'cs'],
        'Non-free': ['ko', 'de', 'hi', 'et', 'pt', 'fr', 'bg'],
    },
    # OMW 1.0
    2013: {
        'Free L': ['en', 'pl', 'fi'],
        'Free M': ['ja', 'fr', 'th', 'ca', 'es', 'zh'],
        'Free S': ['he', 'ar', 'fa', 'nb', 'sv', 'ms', 'id'],
        'Research only': ['nl', 'ko', 'et', 'it', 'ro', 'cs'],
        'Non-free': ['ko', 'de', 'hi', 'et', 'pt', 'bg'],
    },
    2021: {
        'Free L': ['en', 'pl', 'fi', 'nl', 'da'],
        'Free M': ['de', 'ja', 'fr', 'th', 'ca', 'es', 'zh', 'ms', 'id', 'pt',
                   'it', 'el', 'bg', 'hr', 'ro', 'et', 'cs', 'ru', 'mn', 'uz',
                   'tr'],
        'Free S': ['he', 'ar', 'fa', 'nb', 'sv', 'is', 'sk', 'lt', 'xh', 'zu',
                   'my'],
        'Non-free': ['ko', 'hi', 'vi'],
        # TUFS Basic Vocabulary, in the OMW tab format from April 2020
        'Basic vocab.': ['ar', 'de', 'en', 'es', 'fr', 'id', 'ja', 'km', 'ko',
                         'lo', 'mn', 'ms', 'my', 'pt', 'ru', 'th', 'fil', 'tr',
                         'ur', 'vi', 'zh'],
    },
    # OMW 2.0
    2023: {
        'Free L': ['en', 'pl', 'fi', 'nl', 'da'],
        'Free M': ['de', 'ja', 'fr', 'th', 'ca', 'es', 'zh', 'ms', 'id', 'pt',
                   'it', 'el', 'bg', 'hr', 'ro', 'et', 'cs', 'ru', 'mn', 'uz',
                   'tr'],
        'Free S': ['he', 'ar', 'fa', 'nb', 'sv', 'is', 'sk', 'lt', 'xh', 'zu',
                   'my', 'uk'],
        'Non-free': ['ko', 'hi', 'vi'],
        # TUFS Basic Vocabulary (Bond et al., LREC 2020)
        'Basic vocab.': ['ar', 'de', 'en', 'es', 'fr', 'id', 'ja', 'km', 'ko',
                         'lo', 'mn', 'ms', 'my', 'pt', 'ru', 'th', 'fil', 'tr',
                         'ur', 'vi', 'zh'],
    },
}

Style = tuple[str | None, str | None, str | None]


def is_lingua_franca(lang: str, country: str, continent: str) -> bool:
    """Return whether an official language counts as a lingua franca.

    Args:
        lang: Language code.
        country: ISO 3166-1 alpha-2 code.
        continent: The country's continent (Natural Earth).

    Returns:
        True for Russian outside Russia, and for English, French, Portuguese
        and Spanish in Africa and Asia.
    """
    if lang == 'ru':
        return country != 'RU'
    return lang in LINGUA_FRANCA and continent in FRANCA_CONTINENTS


def base_language(code: str) -> str:
    """Return the base language of a BCP 47 tag ('cmn-Hans' -> 'zh').

    Args:
        code: A language tag.

    Returns:
        The language subtag after macrolanguage normalisation.
    """
    return langcodes.standardize_tag(code, macro=True).split('-')[0]


def size_class(n: int) -> str:
    """Return the size class of an open wordnet with n concepts."""
    return next(name for name, minimum in SIZES if n >= minimum)


def classes_from_cygnet(db_path: str) -> dict[str, str]:
    """Return {language: class} for a Cygnet database.

    Args:
        db_path: Path to cygnet.db.

    Returns:
        Open languages by size; restricted languages without an open
        wordnet as 'Non-free'.
    """
    sizes: dict[str, int] = {}
    with sqlite3.connect(db_path) as db:
        rows = db.execute("""
            SELECT l.code, COUNT(DISTINCT s.synset_rowid)
            FROM senses s
            JOIN entries e ON e.rowid = s.entry_rowid
            JOIN languages l ON l.rowid = e.language_rowid
            GROUP BY l.code
        """).fetchall()
    for code, n in rows:
        if code not in NO_COUNTRY:
            lang = base_language(code)
            sizes[lang] = max(n, sizes.get(lang, 0))
    classes = {lang: size_class(n) for lang, n in sizes.items()}
    for lang in RESTRICTED - classes.keys():
        classes[lang] = 'Non-free'
    return classes


def classes_from_hand(year: int) -> dict[str, str]:
    """Return {language: best class} from the lists kept by hand for a year.

    Raises:
        KeyError: If there is no list for the year.
    """
    classes: dict[str, str] = {}
    for cls, langs in HAND[year].items():
        for lang in langs:
            if lang not in classes or RANK[cls] < RANK[classes[lang]]:
                classes[lang] = cls
    return classes


def best(classes: list[str]) -> str | None:
    """Return the best of some classes, or None if there are none."""
    return min(classes, key=RANK.__getitem__) if classes else None


def country_style(country: str, continent: str, classes: dict[str, str]) -> Style:
    """Return (fill, hatch, dots) classes for a country.

    Args:
        country: ISO 3166-1 alpha-2 code.
        continent: Its continent (Natural Earth).
        classes: Class of each language.

    Returns:
        The class of the main official language with a wordnet (None if
        there is none), the class of a second official language to hatch,
        and the class of an official lingua franca (each None if absent).
    """
    shares: dict[str, float] = {}
    for tag, info in get_territory_language_info(country).items():
        if info.get('official_status') in OFFICIAL:
            lang = tag.split('_')[0]
            share = info.get('population_percent') or 0
            shares[lang] = max(shares.get(lang, 0), share)
    francas = {lang for lang in shares if is_lingua_franca(lang, country, continent)}
    known = sorted((lang for lang in shares if lang in classes and lang not in francas),
                   key=lambda lang: -shares[lang])
    fill = classes[known[0]] if known else None
    hatch = best([classes[lang] for lang in known[1:] if shares[lang] >= SECOND_SHARE])
    dots = best([classes[lang] for lang in francas if lang in classes])
    return fill, hatch, dots


def hatch_colour(fill: str | None, hatch: str | None) -> str | None:
    """Return the colour of the hatching, dark if it matches the fill."""
    if not hatch:
        return None
    return SAME_CLASS_HATCH if hatch == fill else CLASSES[hatch]


def shapes() -> Path:
    """Return the country shapes, downloading them if needed."""
    if not SHAPES.exists():
        SHAPES.parent.mkdir(parents=True, exist_ok=True)
        print(f'Downloading {SHAPES_URL}')
        urllib.request.urlretrieve(SHAPES_URL, SHAPES)
    return SHAPES


def draw(year: str, classes: dict[str, str], out: str) -> None:
    """Draw and save the map.

    Args:
        year: Title, e.g. '2026 (Cygnet)'.
        classes: Class of each language.
        out: Output PNG path.
    """
    import geopandas as gpd
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    world = gpd.read_file(shapes())
    world = world[world['CONTINENT'] != 'Antarctica'].to_crs('EPSG:8857')
    styles = [country_style(code, continent, classes) if code != '-99'
              else (None, None, None)
              for code, continent in zip(world['ISO_A2_EH'], world['CONTINENT'])]
    world['fill'] = [CLASSES[f] if f else NO_WORDNET for f, _, _ in styles]
    world['hatch'] = [hatch_colour(f, h) for f, h, _ in styles]
    world['dots'] = [CLASSES[d] if d else None for _, _, d in styles]

    plt.rcParams['hatch.linewidth'] = 1.6
    fig, ax = plt.subplots(figsize=(12, 6.2))
    world.plot(ax=ax, color=world['fill'], edgecolor='white', linewidth=0.3)
    for colour, part in world[world['hatch'].notna()].groupby('hatch'):
        part.plot(ax=ax, facecolor='none', edgecolor=colour, hatch='///', linewidth=0)
    for colour, part in world[world['dots'].notna()].groupby('dots'):
        part.plot(ax=ax, facecolor='none', edgecolor=colour, hatch='..', linewidth=0)
    world.boundary.plot(ax=ax, color='white', linewidth=0.3)
    ax.set_axis_off()
    if os.environ.get('WNMAP_TITLE', '1') != '0':
        ax.set_title(f'Wordnets in {year}', fontsize=18)

    used = {c for style in styles for c in style if c}
    handles = [Patch(facecolor=CLASSES[c], label=c) for c in CLASSES if c in used]
    handles.append(Patch(facecolor=NO_WORDNET, label='No wordnet'))
    if world['hatch'].notna().any():
        handles.append(Patch(facecolor='white', edgecolor='#555555', hatch='///',
                             label='Two or more official languages'))
    if world['dots'].notna().any():
        handles.append(Patch(facecolor='white', edgecolor='#444444', hatch='..',
                             label='Lingua franca (en, fr, pt, es, ru)'))
    ax.legend(handles=handles, loc='lower left', bbox_to_anchor=(-0.06, 0.0),
              fontsize=12, frameon=False)
    fig.savefig(out, dpi=150, bbox_inches='tight')


def main() -> None:
    """Draw the map for YEAR to OUT, from CYGNET_DB if given."""
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    year, out = sys.argv[1], sys.argv[2]
    if len(sys.argv) == 4:
        classes = classes_from_cygnet(sys.argv[3])
    else:
        classes = classes_from_hand(int(year))
    draw(year, classes, out)


if __name__ == '__main__':
    # scripts/statistics.py would shadow the standard library module that
    # geopandas imports
    sys.path.remove(str(Path(__file__).resolve().parent))
    main()
