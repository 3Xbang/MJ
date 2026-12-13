"""A roster code is the person's label, not another actor."""
from ai_film_editor_nodes.nodes.director.cast_names import apply_people, person_name
from ai_film_editor_nodes.nodes.video.cast_ref_generator_node import parse_cast_notes


def test_a_roster_code_is_the_same_person():
    cast, shots = apply_people(
        [
            {"name": "胖叔", "appearance_en": "heavy man in a floral shirt"},
            {"name": "R3 胖叔", "appearance_en": "another heavy man"},
            {"name": "兼职女生", "appearance_en": "student"},
        ],
        [{"character_names": ["R3 胖叔", "胖叔", "兼职女生"]}],
        "编号 R3 胖叔：四十五岁左右。",
    )
    assert [item["name"] for item in cast] == ["胖叔", "兼职女生"]
    assert cast[0]["appearance_en"] == "heavy man in a floral shirt"
    assert shots[0]["character_names"] == ["胖叔", "兼职女生"]


def test_a_bare_code_uses_the_roster():
    cast, shots = apply_people(
        [{"name": "R3", "appearance_en": "floral shirt"}],
        [{"character_names": ["R3"]}],
        "编号 R3 胖叔",
    )
    assert cast[0]["name"] == "胖叔"
    assert shots[0]["character_names"] == ["胖叔"]
    assert person_name("兼职女生") == "兼职女生"


def test_a_note_written_on_the_code_reaches_the_person():
    notes = parse_cast_notes("R3 胖叔: 花衬衫，短裤，凉鞋")
    assert notes == {"胖叔": "花衬衫，短裤，凉鞋"}
