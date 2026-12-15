"""Licences as a clean (name, URL) pair.

Sources give their licence as anything from a free-text name ("CC BY-SA",
"GPL-3") to a URL, or the bare word "wordnet".  The cleaner writes each
``.cyg`` file's licence as two attributes, ``licence`` (a name such as
"CC BY 4.0") and ``licence_url``, from :func:`normalise_licence`.  A value
the table does not know raises :class:`UnknownLicence`;
tests/test_licences.py runs every value seen in the sources through it.
"""

from __future__ import annotations

import re


class UnknownLicence(ValueError):
    """A licence value normalise_licence() cannot name."""


_CC = re.compile(
    r'^(?:https?://)?(?:www\.)?creativecommons\.org/licenses/'
    r'(?P<code>by(?:-nc)?(?:-sa|-nd)?)(?:/(?P<version>\d\.\d))?/?$', re.I)
_CC_NAME = re.compile(r'^CC[ -](?P<code>BY(?:-NC)?(?:-SA|-ND)?)(?:[ -](?P<version>\d\.\d))?$', re.I)

WORDNET = ('WordNet Licence', 'https://wordnet.princeton.edu/license-and-commercial-use')

# Exact values (lowercased, without a trailing slash) and what they are.
_TABLE: dict[str, tuple[str, str]] = {
    'wordnet': WORDNET,
    'https://wordnet.princeton.edu/license-and-commercial-use': WORDNET,
    'http://wordnet.princeton.edu/wordnet/license': WORDNET,
    'https://opensource.org/licenses/mit': ('MIT', 'https://opensource.org/licenses/MIT'),
    'http://opensource.org/licenses/mit': ('MIT', 'https://opensource.org/licenses/MIT'),
    'mit': ('MIT', 'https://opensource.org/licenses/MIT'),
    'https://opensource.org/licenses/bsd-2-clause':
        ('BSD 2-Clause', 'https://opensource.org/licenses/BSD-2-Clause'),
    'https://opensource.org/licenses/apache-2.0':
        ('Apache 2.0', 'https://opensource.org/licenses/Apache-2.0'),
    'gpl-3': ('GPL 3.0', 'https://www.gnu.org/licenses/gpl-3.0.html'),
    'gpl-3.0': ('GPL 3.0', 'https://www.gnu.org/licenses/gpl-3.0.html'),
    'https://www.gnu.org/licenses/gpl-3.0.html': ('GPL 3.0', 'https://www.gnu.org/licenses/gpl-3.0.html'),
    'http://opendefinition.org/licenses/odc-by':
        ('ODC-By', 'https://opendatacommons.org/licenses/by/'),
    'https://opendatacommons.org/licenses/by':
        ('ODC-By', 'https://opendatacommons.org/licenses/by/'),
    'http://www.cecill.info/licenses/licence_cecill-c_v1-en.html':
        ('CeCILL-C', 'http://www.cecill.info/licences/Licence_CeCILL-C_V1-en.html'),
    'http://www.cecill.info/licences/licence_cecill-c_v1-en.html':
        ('CeCILL-C', 'http://www.cecill.info/licences/Licence_CeCILL-C_V1-en.html'),
    # The Chinese Open Wordnet's own licence: a permissive, WordNet-style
    # licence (use, copy, modify and distribute for any purpose, keeping
    # the copyright notice), copyright Francis Bond and Shan Wang.
    'https://bond-lab.github.io/cow/license':
        ('COW Licence', 'https://bond-lab.github.io/cow/LICENSE'),
}


def normalise_licence(value: str | None) -> tuple[str, str]:
    """The name and URL of a licence as a source gives it.

    Args:
        value: The Lexicon's ``license`` attribute.

    Returns:
        (name, URL), e.g. ('CC BY 4.0',
        'https://creativecommons.org/licenses/by/4.0/').

    Raises:
        UnknownLicence: For a missing value or one the table does not know.
    """
    text = (value or '').strip()
    if not text:
        raise UnknownLicence('no licence given')
    match = _CC.match(text) or _CC_NAME.match(text)
    if match:
        code = match['code'].lower()
        version = match['version']
        name = 'CC ' + code.upper() + (f' {version}' if version else '')
        url = f'https://creativecommons.org/licenses/{code}/' + (f'{version}/' if version else '')
        return name, url
    known = _TABLE.get(text.lower().rstrip('/'))
    if known is None:
        raise UnknownLicence(f'unknown licence {value!r}')
    return known
