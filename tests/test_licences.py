"""Tests for cygnet_build/licences.py: the licence table.

Every licence value a source in wordnets.toml carries must be in the
table; a new, unknown one fails here, so it is named before it is built.
"""

import pytest

from cygnet_build.licences import UnknownLicence, normalise_licence

CC_BY_4 = ('CC BY 4.0', 'https://creativecommons.org/licenses/by/4.0/')
CC_BY_SA_4 = ('CC BY-SA 4.0', 'https://creativecommons.org/licenses/by-sa/4.0/')
WORDNET = ('WordNet Licence', 'https://wordnet.princeton.edu/license-and-commercial-use')
MIT = ('MIT', 'https://opensource.org/licenses/MIT')
GPL3 = ('GPL 3.0', 'https://www.gnu.org/licenses/gpl-3.0.html')

# The values seen in the sources of wordnets.toml (December 2026).
SEEN = {
    'https://creativecommons.org/licenses/by/4.0/': CC_BY_4,
    'https://creativecommons.org/licenses/by/4.0': CC_BY_4,
    'http://creativecommons.org/licenses/by/4.0/': CC_BY_4,
    'https://creativecommons.org/licenses/by/3.0/':
        ('CC BY 3.0', 'https://creativecommons.org/licenses/by/3.0/'),
    'https://creativecommons.org/licenses/by/':
        ('CC BY', 'https://creativecommons.org/licenses/by/'),
    'https://creativecommons.org/licenses/by-sa/4.0/': CC_BY_SA_4,
    'https://creativecommons.org/licenses/by-sa/3.0/':
        ('CC BY-SA 3.0', 'https://creativecommons.org/licenses/by-sa/3.0/'),
    'https://creativecommons.org/licenses/by-sa/':
        ('CC BY-SA', 'https://creativecommons.org/licenses/by-sa/'),
    'https://creativecommons.org/licenses/by-nc-sa/4.0/':
        ('CC BY-NC-SA 4.0', 'https://creativecommons.org/licenses/by-nc-sa/4.0/'),
    'https://creativecommons.org/licenses/by-nc/4.0/':
        ('CC BY-NC 4.0', 'https://creativecommons.org/licenses/by-nc/4.0/'),
    'CC BY 3.0': ('CC BY 3.0', 'https://creativecommons.org/licenses/by/3.0/'),
    'CC BY-SA': ('CC BY-SA', 'https://creativecommons.org/licenses/by-sa/'),
    'CC BY-SA 4.0': CC_BY_SA_4,
    'CC BY-NC 3.0': ('CC BY-NC 3.0', 'https://creativecommons.org/licenses/by-nc/3.0/'),
    'wordnet': WORDNET,
    'https://wordnet.princeton.edu/license-and-commercial-use': WORDNET,
    'https://opensource.org/licenses/MIT': MIT,
    'https://opensource.org/licenses/MIT/': MIT,
    'https://opensource.org/licenses/BSD-2-Clause':
        ('BSD 2-Clause', 'https://opensource.org/licenses/BSD-2-Clause'),
    'https://opensource.org/licenses/Apache-2.0':
        ('Apache 2.0', 'https://opensource.org/licenses/Apache-2.0'),
    'GPL-3': GPL3,
    'GPL-3.0': GPL3,
    'http://opendefinition.org/licenses/odc-by/':
        ('ODC-By', 'https://opendatacommons.org/licenses/by/'),
    'http://www.cecill.info/licenses/Licence_CeCILL-C_V1-en.html':
        ('CeCILL-C', 'http://www.cecill.info/licences/Licence_CeCILL-C_V1-en.html'),
    'http://www.cecill.info/licences/Licence_CeCILL-C_V1-en.html':
        ('CeCILL-C', 'http://www.cecill.info/licences/Licence_CeCILL-C_V1-en.html'),
    'https://bond-lab.github.io/cow/LICENSE':
        ('COW Licence', 'https://bond-lab.github.io/cow/LICENSE'),
}


@pytest.mark.parametrize('value, expected', SEEN.items())
def test_seen_values_are_named(value, expected):
    assert normalise_licence(value) == expected


@pytest.mark.parametrize('value', [None, '', '  ', 'some licence', 'https://example.org/licence'])
def test_unknown_value_fails(value):
    with pytest.raises(UnknownLicence):
        normalise_licence(value)
