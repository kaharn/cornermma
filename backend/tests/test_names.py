from datetime import date

import pytest

from app.models import Fighter
from ingest.names import normalize, parse_weight_class, pick_namesake


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Roberto Soldić", "roberto soldic"),
        ("Jan Błachowicz", "jan blachowicz"),
        ("Waldo Cortes-Acosta", "waldo cortes acosta"),
        ("Sean O'Malley", "sean omalley"),
        ("Levi  Rodrigues Jr.", "levi rodrigues jr"),
    ],
)
def test_normalize(raw, expected):
    assert normalize(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("UFC Interim Light Heavyweight Title Bout", "Light Heavyweight"),
        ("UFC Women's Strawweight Title Bout", "Women's Strawweight"),
        ("W Flyweight", "Women's Flyweight"),
        ("Welterweight Bout", "Welterweight"),
        ("Catchweight", "Catch Weight"),
        ("UFC BMF Title Bout", None),
    ],
)
def test_weight_class(raw, expected):
    assert parse_weight_class(raw) == expected


def test_namesakes_are_told_apart_by_weight_and_age():
    flyweight = Fighter(name="Bruno Silva", weight_lbs=125, birth_date=date(1990, 3, 16))
    middleweight = Fighter(name="Bruno Silva", weight_lbs=185, birth_date=date(1989, 7, 13))
    both = [middleweight, flyweight]
    assert pick_namesake(both, "Bantamweight", date(2020, 3, 7)) is flyweight
    assert pick_namesake(both, "Middleweight", date(2023, 4, 22)) is middleweight
    assert pick_namesake(both, "Lightweight", date(2023, 4, 22)) is None  # 30 lbs from each
    assert pick_namesake(both, None, date(2023, 4, 22)) is None

    # By weight alone the retired one (160 lbs) would win this lightweight bout.
    retired = Fighter(name="Jean Silva", weight_lbs=160, birth_date=date(1977, 10, 8))
    active = Fighter(name="Jean Silva", weight_lbs=145, birth_date=date(1996, 12, 27))
    assert pick_namesake([retired, active], "Lightweight", date(2024, 7, 13)) is active
