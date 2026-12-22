"""Tests for cyg.core against the schema-3 fixture database (conftest.py)."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from conftest import make_db
from cyg import (
    AnnotatedString,
    Class,
    Concept,
    Cygnet,
    Gloss,
    Lexeme,
    Pronunciation,
    Relation,
    RelationType,
    Resource,
    Sense,
    Wordform,
)


def ilis(concepts: list[Concept]) -> list[str | None]:
    return [c.ili for c in concepts]


def lemmas(senses: list[Sense]) -> list[str]:
    return [s.lemma for s in senses]


def c(db: Cygnet, ili: str) -> Concept:
    concept = db.concept(ili)
    assert concept is not None
    return concept


def only_sense(db: Cygnet, form: str, lang: str) -> Sense:
    (sense,) = db.senses(form=form, langs=lang)
    return sense


# The fixture's concepts by name.
ENTITY, ANIMAL, DOG, PUPPY = "i1", "i2", "i3", "i4"
CAR, WHEEL, FLEET, STEEL, DOOR = "i5", "i6", "i7", "i8", "i9"
HOT, COLD, WARM = "i10", "i11", "i12"
KILL, DIE, SNORE, SLEEP = "i13", "i14", "i15", "i16"
COFFEE = "i20"


# ---------------------------------------------------------------------------
# Classes
# ---------------------------------------------------------------------------


def test_class_enum_values() -> None:
    assert [m.value for m in Class] == [
        "noun",
        "verb",
        "adj",
        "adv",
        "adp",
        "cconj",
        "sconj",
        "nref",
        "num",
        "det",
        "propn",
        "aux",
        "pron",
        "part",
        "punct",
        "sym",
        "phrase",
    ]
    assert Class.NOUN == "noun"
    assert str(Class.CCONJ) == "cconj"
    assert f"{Class.VERB}" == "verb"


def test_concept_class(db: Cygnet) -> None:
    assert c(db, DOG).pos is Class.NOUN
    assert c(db, HOT).pos == "adj"
    assert c(db, "i19").pos is Class.CCONJ


def test_concepts_filtered_by_class(db: Cygnet) -> None:
    assert ilis(db.concepts(pos="adj")) == [HOT, COLD, WARM]
    assert ilis(db.concepts(pos=Class.CCONJ)) == ["i19"]
    assert db.concepts(pos="phrase") == []


def test_invalid_pos_raises(db: Cygnet) -> None:
    with pytest.raises(ValueError, match="Invalid pos 'n'; the classes are: noun, verb"):
        db.concepts(pos="n")
    with pytest.raises(ValueError, match="Invalid pos"):
        db.senses(pos="NOUN")
    with pytest.raises(ValueError, match="Invalid pos"):
        db.lexemes(pos="conj")


def test_lexeme_poses(db: Cygnet) -> None:
    runs = db.lexemes(form="run")
    assert [lx.poses() for lx in runs] == [[Class.NOUN], [Class.VERB]]
    assert db.lexemes(form="run", pos="verb")[0].all_forms() == ["run", "ran", "runs"]
    assert db.lexemes(form="Hund")[0].poses() == []  # no senses


def test_lexeme_of_several_classes(tmp_path: Path) -> None:
    """A lexeme's senses may have concepts of several classes: poses() gives
    each once, in sense order."""
    path = make_db(tmp_path / "cygnet.db")
    with sqlite3.connect(str(path)) as conn:
        # "run" (en, the noun's lexeme) gets a sense of the verb concept too
        conn.execute(
            "INSERT INTO senses (id, lexeme_rowid, concept_rowid, sense_number)"
            " SELECT x.id || '::' || c.id, x.rowid, c.rowid, 2 FROM lexemes x, concepts c"
            " WHERE x.id = 'en:run~' || ? AND c.ili = 'i18'",
            (hashlib.sha256(b"runs").hexdigest()[:8],),
        )
    conn.close()
    with Cygnet(db_path=str(path), download=False) as other:
        (noun_run,) = other.lexemes(form="run", pos="noun")
        assert noun_run.poses() == [Class.NOUN, Class.VERB]
        assert [s.pos for s in noun_run.senses()] == [Class.NOUN, Class.VERB]
        assert [c.ili for c in noun_run.concepts()] == ["i17", "i18"]


def test_senses_filtered_by_class(db: Cygnet) -> None:
    (sense,) = db.senses(form="run", pos="noun")
    assert sense.pos is Class.NOUN
    assert sense.concept().ili == "i17"


# ---------------------------------------------------------------------------
# Concepts
# ---------------------------------------------------------------------------


def test_concept_attributes(db: Cygnet) -> None:
    dog = c(db, DOG)
    assert dog.ili == DOG
    assert dog.index == f"cili.{DOG}"
    assert not hasattr(dog, "id")  # no rowid: the index is the identifier
    assert repr(dog) == "Concept('cili.i3', pos='noun')"


def test_local_concept_has_no_ili(db: Cygnet) -> None:
    (rex,) = db.concepts(form="Rex")
    assert rex.ili is None
    assert rex.index == "test.rex"  # its id in its wordnet: every concept has one


def test_concept_lookup_by_unknown_ili(db: Cygnet) -> None:
    assert db.concept("i999") is None


def test_concept_lookup_by_index(db: Cygnet) -> None:
    assert db.concept("cili.i3") == c(db, DOG)
    (rex,) = db.concepts(form="Rex")
    assert db.concept("test.rex") == rex
    assert db.concept(rex.index) == rex
    assert db.concept("cili.i999") is None
    assert db.concept("rex") is None
    assert db.concept("I3") is None  # neither an ILI nor an index


def test_lexeme_lookup_by_index(db: Cygnet) -> None:
    (dog,) = db.lexemes(form="dog")
    assert db.lexeme(dog.index) == dog
    assert db.lexeme("en:cold") == db.lexemes(form="cold")[0]
    assert db.lexeme("en:dog") is None  # "dog" has a variant: its index has a hash
    assert db.lexeme("xx:nothing") is None


def test_sense_lookup_by_index(db: Cygnet) -> None:
    for sense in db.senses():
        assert db.sense(sense.index) == sense
    assert db.sense("en:cold::cili.i11") == only_sense(db, "cold", "en")
    assert db.sense("en:cold::cili.i10") is None  # no such pair
    assert db.sense("en:cold") is None  # no separator
    assert db.sense("en:cold|cili.i11") is None  # not the separator
    assert db.sense("") is None


def test_core_concepts(db: Cygnet) -> None:
    assert ilis(db.concepts(core=True)) == [DOG]
    assert DOG not in ilis(db.concepts(core=False))
    assert len(db.concepts(core=False)) == 20
    assert db.concepts(core=True, pos="verb") == []
    assert ilis(db.concepts(form="dog", core=True)) == [DOG]


def test_concepts_all(db: Cygnet) -> None:
    assert len(db.concepts()) == 21


def test_concepts_by_form_and_lang(db: Cygnet) -> None:
    assert ilis(db.concepts(form="dog")) == [DOG]
    assert ilis(db.concepts(form="dogs")) == [DOG]  # any wordform
    assert ilis(db.concepts(form="chien", langs="fr")) == [DOG]
    assert db.concepts(form="chien", langs="en") == []
    assert ilis(db.concepts(langs="de")) == [CAR, COFFEE]
    assert ilis(db.concepts(langs=["fr", "de"])) == [DOG, CAR, HOT, COLD, COFFEE]
    assert db.concepts(form="Dog") == []  # case-sensitive
    assert db.concepts(form="cafe") == []  # and accent-sensitive
    assert ilis(db.concepts(form="café")) == [COFFEE]
    assert ilis(db.concepts(form="Kaffee")) == [COFFEE]
    assert db.concepts(form="kaffee") == []


def test_concepts_by_prefix_and_substring(db: Cygnet) -> None:
    assert ilis(db.concepts(startswith="do")) == [DOG, DOOR]
    assert ilis(db.concepts(contains="ee")) == [WHEEL, FLEET, STEEL, SLEEP, COFFEE]
    assert ilis(db.concepts(contains="%")) == []  # no LIKE wildcards
    assert ilis(db.concepts(startswith="r", pos="verb")) == ["i18"]
    assert ilis(db.concepts(startswith="R")) == [None]  # Rex: case-sensitive
    assert ilis(db.concepts(startswith="caf")) == [COFFEE]
    assert ilis(db.concepts(startswith="café")) == [COFFEE]
    assert db.concepts(startswith="cafe") == []
    assert db.concepts(startswith="K", langs="en") == []
    assert ilis(db.concepts(startswith="")) == ilis(db.concepts(langs=["en", "fr", "de"]))


def test_concepts_normalised(db: Cygnet) -> None:
    """normalised=True matches as the site's search: case and accents ignored."""
    assert ilis(db.concepts(form="Dog", normalised=True)) == [DOG]
    assert ilis(db.concepts(form="CAFE", normalised=True)) == [COFFEE]
    assert ilis(db.concepts(form="kaffee", normalised=True)) == [COFFEE]
    assert ilis(db.concepts(form="rex", normalised=True)) == [None]
    assert ilis(db.concepts(startswith="Ca", normalised=True)) == [CAR, COFFEE]
    assert ilis(db.concepts(startswith="CAFÉ", normalised=True)) == [COFFEE]
    assert ilis(db.concepts(contains="FE", normalised=True)) == [COFFEE]
    assert ilis(db.concepts(contains="fé", normalised=True)) == [COFFEE]
    assert ilis(db.lexemes(form="Café", normalised=True, langs="fr")[0].concepts()) == [COFFEE]
    assert lemmas(db.senses(form="AUTO", normalised=True)) == ["Auto"]


def test_concepts_by_pattern(db: Cygnet) -> None:
    """Wildcards: * for any characters, ? for one; case-sensitive unless normalised."""
    assert ilis(db.concepts(pattern="do*")) == [DOG, DOOR]
    assert ilis(db.concepts(pattern="*eel")) == [WHEEL, STEEL]
    assert ilis(db.concepts(pattern="c?r")) == [CAR]
    assert ilis(db.concepts(pattern="c?r*")) == [CAR]
    assert ilis(db.concepts(pattern="dog")) == [DOG]  # no wildcard: an exact form
    assert db.concepts(pattern="R*", pos="adj") == []
    assert db.concepts(pattern="caf?") == [c(db, COFFEE)]
    assert db.concepts(pattern="cafe") == []
    assert db.concepts(pattern="[dc]og") == []  # "[" is literal, not a GLOB class
    assert ilis(db.concepts(pattern="CAF*", normalised=True)) == [COFFEE]
    assert ilis(db.concepts(pattern="*FE?", normalised=True)) == [COFFEE]
    assert lemmas(db.senses(pattern="*oi*", langs="fr")) == ["froid", "voiture"]
    assert [lx.lemma for lx in db.lexemes(pattern="?a*", langs="de")] == ["Kaffee"]


def test_concepts_invalid_lang(db: Cygnet) -> None:
    with pytest.raises(ValueError, match="Invalid language code: 'xx'"):
        db.concepts(langs="xx")
    with pytest.raises(ValueError, match="'zz'"):
        c(db, DOG).senses(["en", "zz"])


def test_concept_senses_and_lexemes(db: Cygnet) -> None:
    dog = c(db, DOG)
    assert lemmas(dog.senses()) == ["dog", "chien"]
    assert lemmas(dog.senses("fr")) == ["chien"]
    assert [lx.lemma for lx in dog.lexemes()] == ["dog", "chien"]
    assert [lx.lang for lx in c(db, CAR).lexemes(["de", "fr"])] == ["fr", "de"]


def test_core_and_pictograms(db: Cygnet) -> None:
    assert c(db, DOG).is_core
    assert not c(db, CAR).is_core
    assert c(db, DOG).pictograms() == [2253]
    assert c(db, CAR).pictograms() == []


def test_concept_equality_and_hash(db: Cygnet) -> None:
    a, b = c(db, DOG), c(db, DOG)
    assert a == b and hash(a) == hash(b)
    assert a != c(db, CAR)
    assert a != "i3"
    assert len({a, b, c(db, CAR)}) == 2
    assert a.__eq__(only_sense(db, "dog", "en")) is NotImplemented


# ---------------------------------------------------------------------------
# Glosses
# ---------------------------------------------------------------------------


def test_gloss(db: Cygnet) -> None:
    gloss = c(db, DOG).gloss()
    assert isinstance(gloss, Gloss) and isinstance(gloss, AnnotatedString)
    assert gloss.text == "a domesticated canid kept as a pet"
    assert str(gloss) == gloss.text
    assert repr(gloss) == "Gloss('a domesticated canid kept as a pet')"
    assert gloss.lang == "en"
    assert gloss.truncated is False
    assert gloss.translated_from is None


def test_gloss_missing(db: Cygnet) -> None:
    assert c(db, DOG).gloss("de") is None
    assert c(db, PUPPY).glosses() == []


def test_glosses_all_languages(db: Cygnet) -> None:
    assert [g.lang for g in c(db, CAR).glosses()] == ["de", "en"]
    assert [g.lang for g in c(db, DOG).glosses(["fr"])] == ["fr"]


def test_truncated_gloss(db: Cygnet) -> None:
    gloss = c(db, CAR).gloss("de")
    assert gloss is not None
    assert gloss.truncated is True
    assert c(db, CAR).gloss("en").truncated is False  # type: ignore[union-attr]


def test_translated_gloss(db: Cygnet) -> None:
    (rex,) = db.concepts(form="Rex")
    gloss = rex.gloss("en")
    assert gloss is not None
    assert gloss.translated_from == "fr"


def test_sense_tagged_gloss(db: Cygnet) -> None:
    gloss = c(db, DOG).gloss("en")
    assert gloss is not None
    spans = gloss.sense_offsets()
    assert [(gloss.text[s:e], sense.lemma) for sense, s, e in spans] == [
        ("canid", "animal"),
        ("pet", "dog"),
    ]
    assert gloss.sense_offsets() == spans  # loaded once
    assert c(db, CAR).gloss().sense_offsets() == []  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Senses, lexemes, wordforms, examples
# ---------------------------------------------------------------------------


def test_sense_attributes(db: Cygnet) -> None:
    sense = only_sense(db, "dog", "en")
    assert sense.index == sense.lexeme().index + "::" + sense.concept().index
    assert sense.index == "en:dog~" + hashlib.sha256(b"dogs").hexdigest()[:8] + "::cili.i3"
    assert not hasattr(sense, "id")
    assert repr(sense) == f"Sense({sense.index!r})"
    assert sense.lang == "en"
    assert sense.sense_number == 1
    assert sense.concept().ili == DOG
    assert sense.lexeme().lemma == "dog"
    assert sense.pos is Class.NOUN


def test_senses_search(db: Cygnet) -> None:
    assert len(db.senses()) == 28
    assert lemmas(db.senses(form="run")) == ["run", "run"]
    assert lemmas(db.senses(startswith="ch", langs="fr")) == ["chien", "chaud"]
    assert lemmas(db.senses(contains="oi", langs=["fr"])) == ["froid", "voiture"]


def test_sense_examples(db: Cygnet) -> None:
    examples = only_sense(db, "dog", "en").examples()
    assert [e.text for e in examples] == ["the dog barked at the dogs", "a car hit the dog"]
    assert examples[0].lang == "en"
    spans = examples[0].sense_offsets()
    assert [(examples[0].text[s:e], sense.lemma) for sense, s, e in spans] == [
        ("dog", "dog"),
        ("dogs", "dog"),
    ]
    # an example shared by two senses has the tokens of both
    spans = examples[1].sense_offsets()
    assert [(examples[1].text[s:e], sense.lemma) for sense, s, e in spans] == [
        ("car", "car"),
        ("dog", "dog"),
    ]
    assert repr(examples[1]) == "AnnotatedString('a car hit the dog')"
    (car_example,) = only_sense(db, "car", "en").examples()
    assert car_example.text == "a car hit the dog"
    assert only_sense(db, "chien", "fr").examples() == []


def test_lexeme(db: Cygnet) -> None:
    (lexeme,) = db.lexemes(form="dogs")
    assert isinstance(lexeme, Lexeme)
    assert lexeme.lemma == "dog"
    assert lexeme.lang == "en"
    assert lexeme.index == "en:dog~" + hashlib.sha256(b"dogs").hexdigest()[:8]  # variant: dogs
    assert not hasattr(lexeme, "id")
    assert repr(lexeme) == f"Lexeme({lexeme.index!r})"
    assert lexeme.poses() == [Class.NOUN]
    assert lexeme.all_forms() == ["dog", "dogs"]
    assert [s.concept().ili for s in lexeme.senses()] == [DOG]
    assert ilis(lexeme.concepts()) == [DOG]


def test_lexemes_search(db: Cygnet) -> None:
    assert len(db.lexemes()) == 29
    assert [lx.lemma for lx in db.lexemes(langs="de")] == ["Auto", "Hund", "Kaffee"]
    assert [lx.lemma for lx in db.lexemes(startswith="ca", langs=["en"])] == ["car"]
    assert [lx.lemma for lx in db.lexemes(contains="ol")] == ["cold"]
    assert [lx.lemma for lx in db.lexemes(pos="adj", langs="fr")] == ["chaud", "froid"]


def test_wordforms_and_pronunciations(db: Cygnet) -> None:
    lemma, plural = db.lexemes(form="dog")[0].wordforms()
    assert isinstance(lemma, Wordform)
    assert (lemma.form, lemma.rank, lemma.is_lemma, lemma.normalised_form) == (
        "dog",
        0,
        True,
        "dog",
    )
    assert (plural.form, plural.is_lemma) == ("dogs", False)
    assert repr(lemma) == "Wordform('dog')"
    assert lemma.pronunciations() == [
        Pronunciation("dɒɡ", "GB", "dog.mp3"),
        Pronunciation("dɔɡ", None, None),
    ]
    assert plural.pronunciations() == []


# ---------------------------------------------------------------------------
# Relations: hierarchy, inverses, symmetry
# ---------------------------------------------------------------------------


def test_relation_types(db: Cygnet) -> None:
    types = db.relation_types()
    assert all(isinstance(t, RelationType) for t in types)
    by_name = {t.name: t for t in types}
    assert by_name["hyponym_of"] == RelationType("hyponym_of", None, False)
    assert by_name["part_meronym_of"].parent == "meronym_of"
    assert by_name["synecdoche_of"].parent == "metonym_of"
    assert by_name["gradable_opposite"].symmetric is True
    assert by_name["causes"].symmetric is False
    names = [t.name for t in types]
    for t in types:  # parents first
        if t.parent:
            assert names.index(t.parent) < names.index(t.name)


def test_unknown_relation_type(db: Cygnet) -> None:
    with pytest.raises(ValueError, match="Unknown relation type 'hypernym'"):
        c(db, DOG).related("hypernym")
    with pytest.raises(ValueError, match="Unknown relation type"):
        only_sense(db, "hot", "en").relations("holo_part")


def test_hypernyms_parent_type_covers_subtypes_and_untyped(db: Cygnet) -> None:
    # dog class_hyponym_of animal; car hyponym_of (untyped) entity; Rex instance_hyponym_of dog
    assert ilis(c(db, DOG).hypernyms()) == [ANIMAL]
    assert ilis(c(db, CAR).hypernyms()) == [ENTITY]
    (rex,) = db.concepts(form="Rex")
    assert ilis(rex.hypernyms()) == [DOG]
    assert ilis(c(db, ENTITY).hyponyms()) == [ANIMAL, CAR]
    assert ilis(c(db, DOG).hyponyms()) == [PUPPY, None]


def test_hyponymy_subtypes_are_only_themselves(db: Cygnet) -> None:
    (rex,) = db.concepts(form="Rex")
    assert ilis(c(db, DOG).class_hyponyms()) == [PUPPY]
    assert ilis(c(db, DOG).instance_hyponyms()) == [None]
    assert ilis(c(db, DOG).class_hypernyms()) == [ANIMAL]
    assert rex.class_hypernyms() == []
    assert ilis(rex.instance_hypernyms()) == [DOG]
    assert c(db, CAR).class_hypernyms() == []  # untyped hyponym_of is not class_hyponym_of
    assert c(db, ENTITY).class_hyponyms() == [c(db, ANIMAL)]


def test_meronymy_direction(db: Cygnet) -> None:
    # "wheel part_meronym_of car": the wheel is a part of the car.
    car, wheel = c(db, CAR), c(db, WHEEL)
    assert car in wheel.holonyms()
    assert wheel in car.meronyms()
    assert ilis(wheel.part_holonyms()) == [CAR]
    assert ilis(car.part_meronyms()) == [WHEEL]
    assert car.part_holonyms() == []


def test_meronyms_cover_every_subtype_and_untyped(db: Cygnet) -> None:
    car = c(db, CAR)
    # wheel (part), steel (substance), door (untyped meronym_of)
    assert ilis(car.meronyms()) == [WHEEL, STEEL, DOOR]
    assert ilis(car.holonyms()) == [FLEET]  # car member_meronym_of fleet
    assert ilis(car.related("meronym_of", inverse=True)) == [WHEEL, STEEL, DOOR]


def test_meronymy_subtypes(db: Cygnet) -> None:
    car = c(db, CAR)
    assert ilis(car.member_holonyms()) == [FLEET]
    assert ilis(c(db, FLEET).member_meronyms()) == [CAR]
    assert ilis(car.substance_meronyms()) == [STEEL]
    assert ilis(c(db, STEEL).substance_holonyms()) == [CAR]
    assert car.location_meronyms() == [] and car.location_holonyms() == []
    assert car.portion_meronyms() == [] and car.portion_holonyms() == []
    assert car.member_meronyms() == []
    # the untyped one is only in the parent type
    assert c(db, DOOR).part_holonyms() == []
    assert ilis(c(db, DOOR).holonyms()) == [CAR]


def test_symmetric_relations_from_both_ends(db: Cygnet) -> None:
    hot, cold, warm = c(db, HOT), c(db, COLD), c(db, WARM)
    # stored once: hot gradable_opposite cold
    assert ilis(hot.opposites()) == [COLD]
    assert ilis(cold.opposites()) == [HOT]
    assert ilis(cold.related("gradable_opposite")) == [HOT]
    assert ilis(cold.related("gradable_opposite", inverse=True)) == [HOT]
    assert cold.related("complementary_opposite") == []
    assert ilis(hot.similar()) == [WARM]
    assert ilis(warm.similar()) == [HOT]
    assert ilis(c(db, WHEEL).see_also()) == [CAR]
    assert ilis(c(db, CAR).see_also()) == [WHEEL]


def test_causes_and_entails(db: Cygnet) -> None:
    assert ilis(c(db, KILL).causes()) == [DIE]
    assert ilis(c(db, DIE).caused_by()) == [KILL]
    assert c(db, DIE).causes() == []
    assert ilis(c(db, SNORE).entails()) == [SLEEP]
    assert ilis(c(db, SLEEP).entailed_by()) == [SNORE]


def test_concept_relations_both_directions(db: Cygnet) -> None:
    rels = c(db, CAR).relations()
    assert all(isinstance(r, Relation) for r in rels)
    assert [(r.type, r.target.ili, r.inverse) for r in rels] == [
        ("hyponym_of", ENTITY, False),
        ("part_meronym_of", WHEEL, True),
        ("see_also", WHEEL, False),
        ("member_meronym_of", FLEET, False),
        ("substance_meronym_of", STEEL, True),
        ("meronym_of", DOOR, True),
    ]
    assert [(r.type, r.target.ili) for r in c(db, CAR).relations("meronym_of")] == [
        ("part_meronym_of", WHEEL),
        ("member_meronym_of", FLEET),
        ("substance_meronym_of", STEEL),
        ("meronym_of", DOOR),
    ]
    assert [(r.type, r.inverse) for r in c(db, COLD).relations()] == [("gradable_opposite", False)]


def test_sense_relations(db: Cygnet) -> None:
    hot, cold = only_sense(db, "hot", "en"), only_sense(db, "cold", "en")
    assert lemmas(hot.antonyms()) == ["cold"]
    assert lemmas(cold.antonyms()) == ["hot"]
    chaud, froid = only_sense(db, "chaud", "fr"), only_sense(db, "froid", "fr")
    assert lemmas(froid.antonyms()) == ["chaud"]  # gradable_antonym is an antonym
    assert lemmas(froid.related("gradable_antonym")) == ["chaud"]
    assert hot.related("gradable_antonym") == []
    assert chaud.see_also() == []
    assert [(r.type, r.target.lemma, r.inverse) for r in cold.relations()] == [
        ("antonym", "hot", False)
    ]


def test_sense_relation_hierarchy_three_levels(db: Cygnet) -> None:
    # dog/en synecdoche_of animal/en; synecdoche_of < metonym_of < extension_of
    dog, animal = only_sense(db, "dog", "en"), only_sense(db, "animal", "en")
    assert lemmas(dog.related("extension_of")) == ["animal"]
    assert lemmas(dog.related("metonym_of")) == ["animal"]
    assert lemmas(dog.related("synecdoche_of")) == ["animal"]
    assert dog.related("metaphor_of") == []
    assert lemmas(animal.related("extension_of", inverse=True)) == ["dog"]
    assert animal.related("extension_of") == []
    assert [(r.type, r.inverse) for r in animal.relations()] == [("synecdoche_of", True)]


# ---------------------------------------------------------------------------
# Database-level queries
# ---------------------------------------------------------------------------


def test_langs(db: Cygnet) -> None:
    assert db.langs() == {"de": None, "en": "English", "fr": "French"}


def test_resources(db: Cygnet) -> None:
    cili, wn = db.resources()
    assert isinstance(cili, Resource)
    assert cili.code == "cili" and cili.lang is None
    assert wn.lang == "en"
    assert wn.licence == "CC BY 4.0"
    assert wn.licence_url == "https://creativecommons.org/licenses/by/4.0/"
    assert wn.version == "1.0"


def test_build_info(db: Cygnet, db_file: object) -> None:
    assert db.build_version == "20261215000000"
    assert db.schema_version == 3
    assert db.release is None
    assert db.db_path == str(db_file)
    assert repr(db).startswith("Cygnet(storage=Storage(")


def test_missing_rows_raise_lookup_error(db: Cygnet) -> None:
    with pytest.raises(LookupError, match="No concept with rowid 999"):
        db._concept_by_rowid(999)
    with pytest.raises(LookupError, match="No lexeme with rowid 999"):
        db._lexeme_by_rowid(999)


def test_context_manager_closes(db_file: object) -> None:
    with Cygnet(db_path=str(db_file), download=False) as client:
        assert client.concept(DOG) is not None
    from cyg import DatabaseError

    with pytest.raises(DatabaseError, match="closed"):
        client.concept(DOG)


# ---------------------------------------------------------------------------
# API conventions (README, "API conventions")
# ---------------------------------------------------------------------------

#: The properties of each class: single values about the item, no arguments.
PROPERTIES: dict[type, set[str]] = {
    Concept: {"ili", "pos", "index", "is_core"},
    Sense: {"index", "sense_number", "pos", "lang", "lemma"},
    Lexeme: {"index", "lang", "lemma"},
    Wordform: {"form", "normalised_form", "rank", "is_lemma"},
    AnnotatedString: {"text", "lang"},
    Gloss: {"text", "lang", "truncated", "translated_from"},
    Cygnet: {"db_path", "build_version", "schema_version", "release"},
}
#: What a method without arguments may return: other items, collections, or nothing.
ITEMS = {"Concept", "Lexeme", "Sense", "Gloss", "Wordform", "None"}


@pytest.mark.parametrize("cls", list(PROPERTIES), ids=lambda cls: cls.__name__)
def test_api_conventions(cls: type) -> None:
    import inspect

    public = {name: inspect.getattr_static(cls, name) for name in dir(cls) if name[0] != "_"}
    properties = {name for name, value in public.items() if isinstance(value, property)}
    assert properties == PROPERTIES[cls]
    for name in properties:
        returns = public[name].fget.__annotations__["return"]
        assert not returns.startswith(("list[", "dict[")) and returns not in ITEMS, name
    for name, value in public.items():
        if name in properties:
            continue
        params = list(inspect.signature(value).parameters)[1:]
        returns = value.__annotations__["return"]
        assert params or returns.startswith(("list[", "dict[")) or returns in ITEMS, name


def test_sense_index_stored(tmp_path: Path) -> None:
    """A database with senses.id: Sense.index and db.sense() read it."""
    path = make_db(tmp_path / "cygnet.db")
    with sqlite3.connect(str(path)) as conn:
        conn.execute("UPDATE senses SET id = 'stored' WHERE rowid = 1")
    conn.close()
    with Cygnet(db_path=str(path), download=False) as other:
        assert other._sense_index_stored
        assert other.sense("en:cold::cili.i11") == only_sense(other, "cold", "en")
        (entity,) = other.senses(form="entity")
        assert entity.index == "stored"
        assert other.sense("stored") == entity
        assert other.sense("en:entity::cili.i1") is None  # the stored index is read
        for sense in other.senses():
            assert other.sense(sense.index) == sense


def test_sense_index_with_colons_in_the_lemma(tmp_path: Path) -> None:
    """A lemma may contain "::": the index is split at its last one."""
    path = make_db(tmp_path / "cygnet.db")
    with sqlite3.connect(str(path)) as conn:
        lexeme = conn.execute(
            "INSERT INTO lexemes (id, language_rowid) VALUES ('en:a::b', 1)"
        ).lastrowid
        conn.execute(
            "INSERT INTO wordforms (lexeme_rowid, form, normalised_form, rank)"
            " VALUES (?, 'a::b', 'a::b', 0)",
            (lexeme,),
        )
        conn.execute(
            "INSERT INTO senses (id, lexeme_rowid, concept_rowid) VALUES ('en:a::b::cili.i1', ?, 1)",
            (lexeme,),
        )
    conn.close()
    with Cygnet(db_path=str(path), download=False) as other:
        (sense,) = other.senses(form="a::b")
        assert sense.index == "en:a::b::cili.i1"
        assert other.sense("en:a::b::cili.i1") == sense


def test_sense_index_computed(tmp_path: Path) -> None:
    """A database built before senses.id: the index is computed."""
    path = make_db(tmp_path / "cygnet.db", sense_ids=False)
    with Cygnet(db_path=str(path), download=False) as old:
        assert not old._sense_index_stored
        assert only_sense(old, "cold", "en").index == "en:cold::cili.i11"
        for sense in old.senses():
            assert old.sense(sense.index) == sense
        assert old.sense("en:cold") is None  # no separator


# ---------------------------------------------------------------------------
# Relation shortcuts: one per registry type and direction
# ---------------------------------------------------------------------------

#: method: (relation type, inverse), for every concept and sense type of the registry.
CONCEPT_SHORTCUTS = {
    "hypernyms": ("hyponym_of", False),
    "hyponyms": ("hyponym_of", True),
    "class_hypernyms": ("class_hyponym_of", False),
    "class_hyponyms": ("class_hyponym_of", True),
    "instance_hypernyms": ("instance_hyponym_of", False),
    "instance_hyponyms": ("instance_hyponym_of", True),
    "holonyms": ("meronym_of", False),
    "meronyms": ("meronym_of", True),
    "member_holonyms": ("member_meronym_of", False),
    "member_meronyms": ("member_meronym_of", True),
    "part_holonyms": ("part_meronym_of", False),
    "part_meronyms": ("part_meronym_of", True),
    "substance_holonyms": ("substance_meronym_of", False),
    "substance_meronyms": ("substance_meronym_of", True),
    "location_holonyms": ("location_meronym_of", False),
    "location_meronyms": ("location_meronym_of", True),
    "portion_holonyms": ("portion_meronym_of", False),
    "portion_meronyms": ("portion_meronym_of", True),
    "opposites": ("opposite", False),
    "gradable_opposites": ("gradable_opposite", False),
    "complementary_opposites": ("complementary_opposite", False),
    "converse_opposites": ("converse_opposite", False),
    "similar": ("similar", False),
    "see_also": ("see_also", False),
    "value_of": ("value_of", False),
    "values": ("value_of", True),
    "state_of": ("state_of", False),
    "states": ("state_of", True),
    "distinguished_by": ("distinguished_by", False),
    "distinguishes": ("distinguished_by", True),
    "causes": ("causes", False),
    "caused_by": ("causes", True),
    "entails": ("entails", False),
    "entailed_by": ("entails", True),
    "subevent_of": ("subevent_of", False),
    "subevents": ("subevent_of", True),
    "classifier_of": ("classifier_of", False),
    "classified_by": ("classifier_of", True),
    "restrictor_of": ("restrictor_of", False),
    "restricted_by": ("restrictor_of", True),
}
SENSE_SHORTCUTS = {
    "antonyms": ("antonym", False),
    "gradable_antonyms": ("gradable_antonym", False),
    "complementary_antonyms": ("complementary_antonym", False),
    "converse_antonyms": ("converse_antonym", False),
    "extension_of": ("extension_of", False),
    "extensions": ("extension_of", True),
    "metaphor_of": ("metaphor_of", False),
    "metaphors": ("metaphor_of", True),
    "metonym_of": ("metonym_of", False),
    "metonyms": ("metonym_of", True),
    "synecdoche_of": ("synecdoche_of", False),
    "synecdoches": ("synecdoche_of", True),
    "generalisation_of": ("generalisation_of", False),
    "generalisations": ("generalisation_of", True),
    "specialisation_of": ("specialisation_of", False),
    "specialisations": ("specialisation_of", True),
    "similar": ("similar", False),
    "derivations": ("derivation", False),
    "zero_derivations": ("zero_derivation", False),
    "morphological_derivations": ("morphological_derivation", False),
    "pertainym_of": ("pertainym_of", False),
    "pertainyms": ("pertainym_of", True),
    "see_also": ("see_also", False),
}
#: The sense types of the registry (relations.toml [sense.*]); the rest are concept types.
SENSE_TYPES = {
    "antonym", "gradable_antonym", "complementary_antonym", "converse_antonym",
    "extension_of", "metaphor_of", "metonym_of", "synecdoche_of",
    "generalisation_of", "specialisation_of", "see_also", "similar",
    "derivation", "zero_derivation", "morphological_derivation", "pertainym_of",
}  # fmt: skip


@pytest.mark.parametrize(
    ("cls", "shortcuts"), [(Concept, CONCEPT_SHORTCUTS), (Sense, SENSE_SHORTCUTS)]
)
def test_relation_shortcuts(
    db: Cygnet,
    cls: type,
    shortcuts: dict[str, tuple[str, bool]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import RELATION_TYPES

    symmetric = {name for name, _, sym in RELATION_TYPES if sym}
    concept_types = {name for name, _, _ in RELATION_TYPES} - (
        SENSE_TYPES - {"see_also", "similar"}
    )
    types = SENSE_TYPES if cls is Sense else concept_types
    # every type has a shortcut, an asymmetric one in both directions
    expected = {(t, False) for t in types} | {(t, True) for t in types - symmetric}
    assert set(shortcuts.values()) == expected
    # the shortcuts are the class's only methods that call related()
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(cls, "related", lambda self, t, inverse=False: calls.append((t, inverse)))
    item = c(db, DOG) if cls is Concept else only_sense(db, "dog", "en")
    for name, call in shortcuts.items():
        calls.clear()
        getattr(item, name)()
        assert calls == [call], name
        assert getattr(cls, name).__doc__.count(f"``{call[0]}``") == 1, name


def test_new_shortcuts_on_data(db: Cygnet) -> None:
    dog, animal = only_sense(db, "dog", "en"), only_sense(db, "animal", "en")
    assert lemmas(dog.synecdoche_of()) == ["animal"]
    assert lemmas(dog.metonym_of()) == ["animal"]
    assert lemmas(animal.extensions()) == ["dog"]
    assert lemmas(animal.synecdoches()) == ["dog"]
    assert animal.metaphors() == []
    assert ilis(c(db, HOT).gradable_opposites()) == [COLD]
    assert c(db, HOT).complementary_opposites() == []
    froid = only_sense(db, "froid", "fr")
    assert lemmas(froid.gradable_antonyms()) == ["chaud"]
    assert froid.converse_antonyms() == []
