import csv
import io
import logging
import re
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta

import httpx
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Event, Fight, Fighter, FighterAlias, FightStats
from ingest.names import FighterIndex, normalize, parse_weight_class, read_aliases

log = logging.getLogger(__name__)

BASE_URL = "https://raw.githubusercontent.com/Greco1899/scrape_ufc_stats/main/"
COLUMNS = {
    "ufc_event_details.csv": {"EVENT", "URL", "DATE", "LOCATION"},
    "ufc_fighter_tott.csv": {"FIGHTER", "HEIGHT", "WEIGHT", "REACH", "STANCE", "DOB", "URL"},
    "ufc_fight_results.csv": {
        *("EVENT", "BOUT", "OUTCOME", "WEIGHTCLASS", "METHOD"),
        *("ROUND", "TIME", "TIME FORMAT", "URL"),
    },
    "ufc_fight_stats.csv": {
        *("EVENT", "BOUT", "ROUND", "FIGHTER", "KD", "SIG.STR.", "TOTAL STR.", "TD"),
        *("SUB.ATT", "REV.", "CTRL", "HEAD", "BODY", "LEG", "DISTANCE", "CLINCH", "GROUND"),
    },
}
NO_WINNER_METHODS = {"DQ", "Overturned", "Could Not Continue"}
BATCH = 1000

Row = dict[str, str]


def download() -> dict[str, list[Row]]:
    tables = {}
    with httpx.Client(base_url=BASE_URL, timeout=60) as client:
        for name, columns in COLUMNS.items():
            text = client.get(name).raise_for_status().text
            rows = [
                {k: (v or "").strip() for k, v in r.items()}
                for r in csv.DictReader(io.StringIO(text))
            ]
            if not rows or not columns <= rows[0].keys():
                raise ValueError(f"{name}: unexpected format")
            tables[name] = rows
    return tables


def load(session: Session, tables: dict[str, list[Row]]) -> None:
    load_fighters(session, tables["ufc_fighter_tott.csv"])
    events = load_events(session, tables["ufc_event_details.csv"])
    fights = load_fights(session, tables["ufc_fight_results.csv"], events)
    load_stats(session, tables["ufc_fight_stats.csv"], fights)


def load_fighters(session: Session, rows: list[Row]) -> None:
    aliases = defaultdict(list)
    for alias in read_aliases():
        aliases[alias["profile_url"]].append(normalize(alias["alias"]))
    by_url = {}
    without_profile = {}
    for fighter in session.scalars(select(Fighter)):
        if fighter.ufcstats_url:
            by_url[fighter.ufcstats_url] = fighter
        else:
            without_profile[normalize(fighter.name)] = fighter
    namesakes = Counter(normalize(r["FIGHTER"]) for r in rows)

    for row in rows:
        url, name = row["URL"], normalize(row["FIGHTER"])
        fighter = by_url.get(url)
        if fighter is None and namesakes[name] == 1:
            # The profile appeared after we had met this fighter in a card or in the results.
            fighter = next(
                (without_profile.pop(n) for n in [name, *aliases[url]] if n in without_profile),
                None,
            )
        if fighter is None:
            fighter = Fighter()
            session.add(fighter)
        by_url[url] = fighter
        fighter.ufcstats_url = url
        fighter.name = row["FIGHTER"]
        fighter.height_cm = parse_height(row["HEIGHT"])
        fighter.reach_cm = parse_inches(row["REACH"])
        fighter.weight_lbs = parse_int(row["WEIGHT"].removesuffix(" lbs."))
        fighter.stance = row["STANCE"] or None
        fighter.birth_date = parse_date(row["DOB"], "%b %d, %Y")
    session.flush()

    known = {(a.alias, a.fighter_id) for a in session.scalars(select(FighterAlias))}
    for url, names in aliases.items():
        if url not in by_url:
            log.warning("aliases.csv: no profile %s", url)
            continue
        for name in names:
            if (name, by_url[url].id) not in known:
                session.add(FighterAlias(alias=name, fighter_id=by_url[url].id, source="manual"))
    session.flush()


def load_events(session: Session, rows: list[Row]) -> dict[str, Event]:
    saved = list(session.scalars(select(Event)))
    by_url = {e.ufcstats_url: e for e in saved if e.ufcstats_url}
    announced = [e for e in saved if not e.ufcstats_url]
    by_name = {}
    for row in rows:
        day = parse_date(row["DATE"], "%B %d, %Y")
        if day is None:
            raise ValueError(f"event without a date: {row['EVENT']}")
        event = by_url.get(row["URL"]) or same_day_event(announced, day)
        if event is None:
            event = Event()
            session.add(event)
        elif event in announced:
            announced.remove(event)
        event.ufcstats_url = row["URL"]
        event.name = row["EVENT"]
        event.location = row["LOCATION"]
        event.status = "completed"
        event.event_date = day
        event.updated_at = datetime.now(UTC)
        by_name[event.name] = event
    session.flush()
    return by_name


def same_day_event(events: list[Event], day: date) -> Event | None:
    """Sources name events differently, and the date depends on the time zone."""
    near = [e for e in events if abs(e.event_date - day) <= timedelta(days=1)]
    if len(near) > 1:
        log.warning("%s: several events around this date: %s", day, [e.name for e in near])
    return near[0] if len(near) == 1 else None


def load_fights(
    session: Session, rows: list[Row], events: dict[str, Event]
) -> dict[tuple[str, str], tuple[Fight, dict[str, int]] | None]:
    """Returns fights by (event, bout), or None where the same bout happened twice in a night."""
    index = FighterIndex(session)
    saved = list(session.scalars(select(Fight)))
    by_url = {f.ufcstats_url: f for f in saved if f.ufcstats_url}
    announced = {
        (f.event_id, f.fighter_a_id, f.fighter_b_id): f for f in saved if not f.ufcstats_url
    }
    result: dict[tuple[str, str], tuple[Fight, dict[str, int]] | None] = {}
    seen, skipped = set(), {}
    for row in rows:
        url, event = row["URL"], events.get(row["EVENT"])
        if event is None:
            skipped[url] = f"{row['EVENT']}: {row['BOUT']}"
            continue
        if url in seen:
            continue
        seen.add(url)
        weight_class = parse_weight_class(row["WEIGHTCLASS"])
        names = row["BOUT"].split(" vs. ")
        first, second = (index.for_result(n.strip(), weight_class, event.event_date) for n in names)
        a, b = sorted((first.id, second.id))

        fight = by_url.get(url) or announced.pop((event.id, a, b), None)
        if fight is None:
            fight = Fight()
            session.add(fight)
        fight.ufcstats_url = url
        fight.event_id = event.id
        fight.fighter_a_id, fight.fighter_b_id = a, b
        fight.weight_class = weight_class
        fight.scheduled_rounds = parse_rounds(row["TIME FORMAT"])
        fight.method = row["METHOD"]
        fight.end_round = int(row["ROUND"])
        fight.end_time = row["TIME"]
        fight.status = "completed"
        fight.winner_id = None
        if row["METHOD"] not in NO_WINNER_METHODS:
            fight.winner_id = {"W/L": first.id, "L/W": second.id}.get(row["OUTCOME"])

        key = (row["EVENT"], row["BOUT"])
        result[key] = (
            None if key in result else (fight, dict(zip(names, (first.id, second.id), strict=True)))
        )
    session.flush()
    # Renamed events repeat their fights under both names, so report only the fights we truly lost.
    for url in skipped.keys() - seen:
        log.warning("event is missing from the event list, fight skipped: %s", skipped[url])
    session.execute(
        update(Fight)
        .where(Fight.status == "scheduled", Fight.event_id.in_([e.id for e in events.values()]))
        .values(status="cancelled")
    )
    return result


def load_stats(session: Session, rows: list[Row], fights: dict) -> None:
    values = []
    for row in rows:
        fight_and_ids = fights.get((row["EVENT"], row["BOUT"]))
        if fight_and_ids is None or not row["FIGHTER"]:
            continue
        fight, fighter_ids = fight_and_ids
        value = {
            "fight_id": fight.id,
            "fighter_id": fighter_ids[row["FIGHTER"]],
            "round": int(row["ROUND"].removeprefix("Round ")),
            "knockdowns": int(float(row["KD"])),
            "sub_attempts": int(float(row["SUB.ATT"])),
            "reversals": int(float(row["REV."])),
            "control_seconds": parse_clock(row["CTRL"]),
        }
        for prefix, column in {
            "sig": "SIG.STR.",
            "total": "TOTAL STR.",
            "td": "TD",
            "head": "HEAD",
            "body": "BODY",
            "leg": "LEG",
            "distance": "DISTANCE",
            "clinch": "CLINCH",
            "ground": "GROUND",
        }.items():
            landed, attempted = row[column].split(" of ")
            value[f"{prefix}_landed"], value[f"{prefix}_attempted"] = int(landed), int(attempted)
        values.append(value)

    for start in range(0, len(values), BATCH):
        query = insert(FightStats).values(values[start : start + BATCH])
        updated = {c.name: c for c in query.excluded if c.name != "id"}
        session.execute(
            query.on_conflict_do_update(
                index_elements=["fight_id", "fighter_id", "round"], set_=updated
            )
        )


def parse_int(raw: str) -> int | None:
    return int(raw) if raw.isdigit() else None


def parse_date(raw: str, fmt: str) -> date | None:
    return None if raw in ("", "--") else datetime.strptime(raw, fmt).date()


def parse_inches(raw: str) -> float | None:
    match = re.fullmatch(r'([\d.]+)"', raw)
    return round(float(match[1]) * 2.54, 1) if match else None


def parse_height(raw: str) -> float | None:
    match = re.fullmatch(r"(\d+)' (\d+)\"", raw)
    return round((int(match[1]) * 12 + int(match[2])) * 2.54, 1) if match else None


def parse_rounds(time_format: str) -> int | None:
    """Reads the scheduled length. The last round fought would leak how the fight ended."""
    match = re.match(r"(\d+) Rnd", time_format)
    return int(match[1]) if match else None


def parse_clock(raw: str) -> int | None:
    if ":" not in raw:
        return None
    minutes, seconds = raw.split(":")
    return int(minutes) * 60 + int(seconds)
