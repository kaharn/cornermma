import csv
import logging
import re
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Fighter, FighterAlias

log = logging.getLogger(__name__)

ALIASES_FILE = Path(__file__).with_name("aliases.csv")

# Longest names first, so that "Light Heavyweight" is not read as "Heavyweight".
WEIGHT_LIMITS = {
    "Light Heavyweight": 205,
    "Heavyweight": 265,
    "Middleweight": 185,
    "Welterweight": 170,
    "Lightweight": 155,
    "Featherweight": 145,
    "Bantamweight": 135,
    "Flyweight": 125,
    "Strawweight": 115,
}
MAX_WEIGHT_GAP = 35  # the widest jump of two divisions, 170 to 205 lbs
HEAVY = 215  # heavyweight has no weight to cut to, so it counts as one division above 205


def normalize(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name.replace("ł", "l").replace("Ł", "L"))
    ascii_name = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^\w\s]", "", ascii_name.replace("-", " ")).split())


def parse_weight_class(raw: str) -> str | None:
    if re.search(r"catch ?weight", raw, re.I):
        return "Catch Weight"
    for name in WEIGHT_LIMITS:
        if name in raw:
            women = "Women's" in raw or raw.startswith("W ")
            return f"Women's {name}" if women else name
    return None


def weight_gap(fighter: Fighter, weight_class: str | None) -> float | None:
    limit = WEIGHT_LIMITS.get((weight_class or "").removeprefix("Women's "))
    if limit is None or fighter.weight_lbs is None:
        return None
    return abs(min(fighter.weight_lbs, HEAVY) - min(limit, HEAVY))


def read_aliases() -> list[dict[str, str]]:
    with ALIASES_FILE.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


class FighterIndex:
    """Finds fighters by name and creates the ones the sources give no profile for."""

    def __init__(self, session: Session):
        self.session = session
        self.by_name: dict[str, list[Fighter]] = defaultdict(list)
        fighters = {f.id: f for f in session.scalars(select(Fighter))}
        for fighter in fighters.values():
            self.add(normalize(fighter.name), fighter)
        for alias in session.scalars(select(FighterAlias)):
            self.add(alias.alias, fighters[alias.fighter_id])

    def add(self, key: str, fighter: Fighter) -> None:
        if fighter not in self.by_name[key]:
            self.by_name[key].append(fighter)

    def for_result(self, name: str, weight_class: str | None, on: date) -> Fighter:
        """Results and profiles come from one site, so a single profile is the right one."""
        profiles = [f for f in self.by_name[normalize(name)] if f.ufcstats_url]
        if len(profiles) == 1:
            return profiles[0]
        return pick_namesake(profiles, weight_class, on) or self._without_profile(name)

    def for_card(self, name: str, weight_class: str | None, on: date) -> Fighter:
        """A newcomer may share a name with a known fighter, so the weight must fit as well."""
        profiles = [f for f in self.by_name[normalize(name)] if f.ufcstats_url]
        match = profiles[0] if len(profiles) == 1 else pick_namesake(profiles, weight_class, on)
        if match and (weight_gap(match, weight_class) or 0) > MAX_WEIGHT_GAP:
            log.warning("%s: the weight differs from %s", name, match.ufcstats_url)
            match = None
        return match or self._without_profile(name)

    def _without_profile(self, name: str) -> Fighter:
        key = normalize(name)
        for fighter in self.by_name[key]:
            if not fighter.ufcstats_url:
                return fighter
        log.warning("%s: no matching profile, creating a fighter without one", name)
        fighter = Fighter(name=name)
        self.session.add(fighter)
        self.session.flush()
        self.add(key, fighter)
        return fighter


def pick_namesake(fighters: list[Fighter], weight_class: str | None, on: date) -> Fighter | None:
    """Returns the only plausible namesake by age and weight, or None when it is unclear."""
    in_age = [f for f in fighters if not f.birth_date or 18 <= (on - f.birth_date).days / 365 < 46]
    gaps = sorted(
        ((gap, f) for f in in_age if (gap := weight_gap(f, weight_class)) is not None),
        key=lambda pair: pair[0],
    )
    if not gaps or (len(gaps) > 1 and gaps[0][0] == gaps[1][0]):
        return None
    return gaps[0][1]
