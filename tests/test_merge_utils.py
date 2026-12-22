"""Unit tests for utility functions in cygnet_build.merge."""


from cygnet_build.merge import normalise_form, remove_accents


class TestRemoveAccents:
    def test_plain_ascii_unchanged(self):
        assert remove_accents("hello world") == "hello world"

    def test_accented_characters_stripped(self):
        assert remove_accents("café") == "cafe"

    def test_combining_diacritics_stripped(self):
        # NFD: 'e' + combining acute accent
        assert remove_accents("e\u0301") == "e"

    def test_empty_string(self):
        assert remove_accents("") == ""

    def test_non_latin_script_unaffected(self):
        # CJK characters have no combining marks; should pass through
        result = remove_accents("日本語")
        assert result == "日本語"

    def test_multiple_accents(self):
        assert remove_accents("naïve résumé") == "naive resume"


class TestNormaliseForm:
    def test_plain_ascii_unchanged(self):
        assert normalise_form("hello") == "hello"

    def test_empty_string(self):
        assert normalise_form("") == ""

    def test_nfd_input_composed_to_nfc(self):
        # 'e' + combining acute accent (NFD) -> precomposed 'é' (NFC)
        nfd = "é"
        assert normalise_form(nfd) == "é"

    def test_nfc_input_unchanged(self):
        nfc = "é"
        assert normalise_form(nfc) == nfc

    def test_nfc_and_nfd_variants_become_identical(self):
        nfc = "café"
        nfd = "café"
        assert normalise_form(nfc) == normalise_form(nfd)


