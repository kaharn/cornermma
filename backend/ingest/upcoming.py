import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Event, Fight, Fighter
from ingest.history import same_day_event
from ingest.names import FighterIndex, parse_weight_class

log = logging.getLogger(__name__)

URL = "https://en.wikipedia.org/w/api.php"
USER_AGENT = "ufc-schedule-reader/0.1 (one run a day; python-httpx)"
LIST_PAGE = "List of UFC events"
CACHE = Path("data/wikipedia.json")
DAYS_AHEAD = 60
ATTEMPTS = 5

Pages = list[dict]


@dataclass
class Bout:
    weight_class: str | None
    names: tuple[str, str | None]  # None is an opponent to be determined
    rounds: int | None
    road_to_ufc: bool


@dataclass
class Card:
    name: str
    day: date
    location: str | None
    bouts: list[Bout]


def download() -> Pages:
    """Wikipedia is asked once a day: repeated runs reuse the saved answer."""
    today = datetime.now(UTC).date().isoformat()
    if CACHE.exists() and (saved := json.loads(CACHE.read_text()))["day"] == today:
        return saved["pages"]
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60) as client:
        titles = scheduled_titles(fetch(client, [LIST_PAGE])[0]["text"])
        time.sleep(1)
        pages = fetch(client, titles)
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps({"day": today, "pages": pages}))
    return pages


def fetch(client: httpx.Client, titles: list[str]) -> Pages:
    params = {
        **{"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main"},
        **{"redirects": 1, "format": "json", "formatversion": 2, "titles": "|".join(titles)},
    }
    for attempt in range(ATTEMPTS):
        response = client.get(URL, params=params)
        if response.status_code != 429:
            break
        wait = response.headers.get("retry-after", "")
        time.sleep(int(wait) if wait.isdigit() else 30 * (attempt + 1))
    pages = []
    for page in response.raise_for_status().json()["query"]["pages"]:
        if "revisions" in page:
            text = page["revisions"][0]["slots"]["main"]["content"]
            pages.append({"id": page["pageid"], "title": page["title"], "text": text})
        else:
            log.warning("Wikipedia page is missing: %s", page.get("title"))
    if not pages:
        raise ValueError("Wikipedia returned no pages")
    return pages


def scheduled_titles(text: str) -> list[str]:
    """Titles from the first column of the "Scheduled events" table."""
    section = re.search(r"==\s*Scheduled events\s*==(.*?)\n\|\}", text, re.S)
    rows = section[1].split("\n|-") if section else []
    titles = [m[1].strip() for row in rows if (m := re.match(r"\s*\|\s*\[\[([^\]|#]+)", row))]
    if not titles:
        raise ValueError("the table of scheduled events was not found")
    return titles


def clean(text: str) -> str:
    """Drops comments, references and links, leaving only the bout templates."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<ref[^>]*/>|<ref.*?</ref>", "", text, flags=re.S | re.I)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]|]*)\]\]", r"\1", text).replace("&nbsp;", " ")
    text = re.sub(r"\{\{\s*nowrap\s*\|([^{}]*)\}\}", r"\1", text, flags=re.I)
    keep = r"MMAevent bout|Infobox"
    while (shorter := re.sub(rf"\{{\{{(?!\s*(?:{keep}))[^{{}}]*\}}\}}", "", text)) != text:
        text = shorter
    return re.sub(r"<[^>]+>|'{2,}", "", text)


def parse_name(raw: str) -> str | None:
    """Returns None for an opponent to be determined."""
    name = " ".join(re.sub(r"\([^)]*\)", "", raw).split())
    if not name:
        raise ValueError(f"empty fighter name: {raw!r}")
    return None if re.fullmatch(r"TB[AD]|to be (determined|announced)", name, re.I) else name


def make_bout(raw_class: str, first: str, second: str, rounds: int | None, road: bool):
    a, b = parse_name(first), parse_name(second)
    if a is None:
        a, b = b, a
    return Bout(parse_weight_class(raw_class), (a, b), rounds, road) if a else None


def parse_card(page: dict) -> Card:
    start = re.search(
        r"\{\{\s*start date\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)", page["text"], re.I
    )
    if start is None:
        raise ValueError("no start date")
    text = clean(page["text"])
    bouts = []
    for number, body in enumerate(re.findall(r"\{\{\s*MMAevent bout\s*\|([^{}]*)\}\}", text)):
        fields = [f.strip() for f in body.split("|")]
        if len(fields) < 4:
            raise ValueError(f"unexpected bout template: {fields}")
        note = " ".join(fields[4:])
        # Wikipedia does not state the length: main events and title fights last five rounds.
        five = number == 0 or "Championship" in note
        bouts.append(
            make_bout(fields[0], fields[1], fields[3], 5 if five else 3, "Road to UFC" in note)
        )
    announced = re.search(r"==\s*Announced bouts\s*==(.*?)(?:\n==|\Z)", text, re.S | re.I)
    for line in re.findall(r"^\*\s*(.+)$", announced[1] if announced else "", re.M):
        match = re.fullmatch(r"([^:]+):\s*(.+?)\s+vs\.?\s+(.+?)\s*", line)
        if match is None:
            raise ValueError(f"unexpected announced bout: {line}")
        bouts.append(make_bout(match[1], match[2], match[3], None, "Road to UFC" in match[1]))
    name = re.search(r"^\|\s*name\s*=\s*(\S.*)$", text, re.M)
    city = re.search(r"^\|\s*city\s*=\s*(\S.*)$", text, re.M)
    return Card(
        name=name[1].strip() if name else page["title"],
        day=date(*map(int, start.groups())),
        location=city[1].strip() if city else None,
        bouts=[b for b in bouts if b],
    )


def load(session: Session, pages: Pages, today: date | None = None) -> None:
    today = today or datetime.now(UTC).date()
    index = FighterIndex(session)
    known = set(session.scalars(select(Event.wiki_page_id).where(Event.wiki_page_id.is_not(None))))
    for page in pages:
        try:
            card = parse_card(page)
        except ValueError as error:
            log.error("%s: %s, keeping the saved card", page["title"], error)
            continue
        # A saved event may be postponed beyond the window, its date must still change.
        near = card.day <= today + timedelta(days=DAYS_AHEAD) or page["id"] in known
        if today <= card.day and near:
            load_card(session, index, page["id"], card)


def load_card(session: Session, index: FighterIndex, page_id: int, card: Card) -> None:
    if not card.bouts:
        log.warning("%s: no bouts on the page, keeping the saved card", card.name)
        return
    # Pages get renamed ("Bonfim vs. Brady" became "Brady vs. Bonfim"), the page id stays.
    event = session.scalar(select(Event).where(Event.wiki_page_id == page_id))
    if event is None:
        unlinked = list(session.scalars(select(Event).where(Event.wiki_page_id.is_(None))))
        event = same_day_event(unlinked, card.day)
    if event is None:
        event = Event(status="scheduled")
        session.add(event)
    event.wiki_page_id = page_id
    if event.status == "completed":
        return
    event.name, event.event_date, event.location = card.name, card.day, card.location
    event.updated_at = datetime.now(UTC)
    session.flush()

    saved = {
        (f.fighter_a_id, f.fighter_b_id): f
        for f in session.scalars(select(Fight).where(Fight.event_id == event.id))
    }
    announced = {}
    for bout in card.bouts:
        fighters = [index.for_card(n, bout.weight_class, card.day) for n in bout.names if n]
        ids = sorted(f.id for f in fighters)
        announced[ids[0], ids[1] if len(ids) == 2 else None] = bout
    for pair, bout in announced.items():
        fight = saved.get(pair) or named_opponent(saved, announced, pair)
        if fight is None:
            fight = Fight(event_id=event.id)
            session.add(fight)
        fight.fighter_a_id, fight.fighter_b_id = pair
        fight.weight_class = bout.weight_class
        fight.scheduled_rounds = bout.rounds
        fight.is_road_to_ufc = bout.road_to_ufc
        fight.status = "scheduled"
    for pair, fight in saved.items():
        if (fight.fighter_a_id, fight.fighter_b_id) not in announced:
            if fight.status != "cancelled":
                log.info("%s: fight %s %s is off the card", card.name, fight.id, pair)
            fight.status = "cancelled"
    session.flush()


def named_opponent(saved: dict, announced: dict, pair: tuple[int, int | None]) -> Fight | None:
    """Finds the saved "fighter vs. TBD" bout whose opponent has now been named."""
    if pair[1] is None:
        return None
    waiting = [(i, None) for i in pair if (i, None) in saved and (i, None) not in announced]
    return saved[waiting[0]] if waiting else None


def report(session: Session) -> None:
    today = datetime.now(UTC).date()
    events = session.scalars(
        select(Event)
        .where(Event.status == "scheduled", Event.event_date >= today)
        .order_by(Event.event_date)
    )
    fought = select(Fight.id).where(
        Fight.status == "completed",
        (Fight.fighter_a_id == Fighter.id) | (Fight.fighter_b_id == Fighter.id),
    )
    for event in events:
        fights = list(
            session.scalars(
                select(Fight).where(Fight.event_id == event.id, Fight.status == "scheduled")
            )
        )
        ids = {i for f in fights for i in (f.fighter_a_id, f.fighter_b_id) if i}
        unknown = session.scalars(
            select(Fighter.name).where(
                Fighter.id.in_(ids), Fighter.ufcstats_url.is_(None), ~fought.exists()
            )
        ).all()
        print(
            f"{event.event_date} | {event.name} | fights {len(fights)}"
            f" | not in the database {len(unknown)}: {', '.join(sorted(unknown)) or '-'}"
        )
