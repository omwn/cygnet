"""Tests for cyg.core against the schema-2 fixture database (conftest.py)."""

from __future__ import annotations

import hashlib

import pytest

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
    assert c(db, DOG).class_ is Class.NOUN
    assert c(db, HOT).class_ == "adj"
    assert c(db, "i19").class_ is Class.CCONJ


def test_concepts_filtered_by_class(db: Cygnet) -> None:
    assert ilis(db.concepts(class_="adj")) == [HOT, COLD, WARM]
    assert ilis(db.concepts(class_=Class.CCONJ)) == ["i19"]
    assert db.concepts(class_="phrase") == []


def test_invalid_class_raises(db: Cygnet) -> None:
    with pytest.raises(ValueError, match="Invalid class 'n'"):
        db.concepts(class_="n")
    with pytest.raises(ValueError, match="Invalid class"):
        db.senses(class_="NOUN")
    with pytest.raises(ValueError, match="Invalid class"):
        db.lexemes(class_="conj")


def test_lexemes_split_by_class(db: Cygnet) -> None:
    runs = db.lexemes(form="run")
    assert [lx.class_ for lx in runs] == [Class.NOUN, Class.VERB]
    assert db.lexemes(form="run", class_="verb")[0].all_forms() == ["run", "ran", "runs"]
    assert db.lexemes(form="Hund")[0].class_ is None  # no senses


def test_senses_filtered_by_class(db: Cygnet) -> None:
    (sense,) = db.senses(form="run", class_="noun")
    assert sense.class_ is Class.NOUN
    assert sense.concept().ili == "i17"


# ---------------------------------------------------------------------------
# Concepts
# ---------------------------------------------------------------------------


def test_concept_attributes(db: Cygnet) -> None:
    dog = c(db, DOG)
    assert dog.ili == DOG
    assert dog.index == f"cili.{DOG}"
    assert dog.id == 3
    assert repr(dog) == "Concept(id=3, ili='i3', class_='noun')"


def test_local_concept_has_no_ili(db: Cygnet) -> None:
    (rex,) = db.concepts(form="Rex")
    assert rex.ili is None
    assert rex.index == "test.rex"  # its id in its wordnet: every concept has one


def test_concept_lookup_by_unknown_ili(db: Cygnet) -> None:
    assert db.concept("i999") is None


def test_concepts_all(db: Cygnet) -> None:
    assert len(db.concepts()) == 20


def test_concepts_by_form_and_lang(db: Cygnet) -> None:
    assert ilis(db.concepts(form="dog")) == [DOG]
    assert ilis(db.concepts(form="dogs")) == [DOG]  # any wordform
    assert ilis(db.concepts(form="chien", langs="fr")) == [DOG]
    assert db.concepts(form="chien", langs="en") == []
    assert ilis(db.concepts(langs="de")) == [CAR]
    assert ilis(db.concepts(langs=["fr", "de"])) == [DOG, CAR, HOT, COLD]
    assert db.concepts(form="Dog") == []  # case-sensitive


def test_concepts_by_prefix_and_substring(db: Cygnet) -> None:
    assert ilis(db.concepts(startswith="do")) == [DOG, DOOR]
    assert ilis(db.concepts(contains="ee")) == [WHEEL, FLEET, STEEL, SLEEP]
    assert ilis(db.concepts(contains="%")) == []  # no LIKE wildcards
    assert ilis(db.concepts(startswith="r", class_="verb")) == ["i18"]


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
    assert sense.index == str(sense.id)
    assert repr(sense) == f"Sense(id={sense.id})"
    assert sense.lang == "en"
    assert sense.sense_index == 1
    assert sense.concept().ili == DOG
    assert sense.lexeme().lemma == "dog"
    assert sense.class_ is Class.NOUN


def test_senses_search(db: Cygnet) -> None:
    assert len(db.senses()) == 25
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
    assert repr(lexeme) == f"Lexeme(id={lexeme.id}, lemma='dog', lang='en')"
    assert lexeme.class_ is Class.NOUN
    assert lexeme.all_forms() == ["dog", "dogs"]
    assert [s.concept().ili for s in lexeme.senses()] == [DOG]
    assert ilis(lexeme.concepts()) == [DOG]


def test_lexemes_search(db: Cygnet) -> None:
    assert len(db.lexemes()) == 26
    assert [lx.lemma for lx in db.lexemes(langs="de")] == ["Auto", "Hund"]
    assert [lx.lemma for lx in db.lexemes(startswith="ca", langs=["en"])] == ["car"]
    assert [lx.lemma for lx in db.lexemes(contains="ol")] == ["cold"]
    assert [lx.lemma for lx in db.lexemes(class_="adj", langs="fr")] == ["chaud", "froid"]


def test_wordforms_and_pronunciations(db: Cygnet) -> None:
    lemma, plural = db.lexemes(form="dog")[0].wordforms()
    assert isinstance(lemma, Wordform)
    assert (lemma.form, lemma.rank, lemma.is_lemma, lemma.normalized_form) == (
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
    assert db.schema_version == 2
    assert db.release is None
    assert db.db_path == str(db_file)
    assert repr(db).startswith("Cygnet(storage=Storage(")


def test_missing_rows_raise_lookup_error(db: Cygnet) -> None:
    with pytest.raises(LookupError, match="No concept with id 999"):
        db._concept_by_rowid(999)
    with pytest.raises(LookupError, match="No sense with id 999"):
        db._sense_by_rowid(999)
    with pytest.raises(LookupError, match="No lexeme with id 999"):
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
    Concept: {"id", "ili", "class_", "index", "is_core"},
    Sense: {"id", "index", "sense_index", "class_", "lang", "lemma"},
    Lexeme: {"id", "index", "lang", "lemma", "class_"},
    Wordform: {"id", "form", "normalized_form", "rank", "is_lemma"},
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
