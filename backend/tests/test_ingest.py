from datetime import date

import httpx
import pytest
from sqlalchemy import func, select

from app.models import Event, Fight, Fighter, FightStats
from ingest import history, upcoming

EVENT = "UFC Test: Alpha vs. Beta"


def profile(name, url, weight="155 lbs.", dob="Jan 01, 1995"):
    return dict(
        FIGHTER=name,
        HEIGHT="5' 10\"",
        WEIGHT=weight,
        REACH='70"',
        STANCE="Orthodox",
        DOB=dob,
        URL=url,
    )


def result(bout, url, outcome="W/L", event=EVENT, **extra):
    row = dict(EVENT=event, BOUT=bout, OUTCOME=outcome, WEIGHTCLASS="Lightweight Bout", URL=url)
    row |= {"METHOD": "KO/TKO", "ROUND": "1", "TIME": "2:00", "TIME FORMAT": "5 Rnd (5-5-5-5-5)"}
    return row | extra


def stat(bout, fighter, event=EVENT):
    row = dict(EVENT=event, BOUT=bout, ROUND="Round 1", FIGHTER=fighter, KD="1.0", CTRL="1:05")
    row |= {"SUB.ATT": "0.0", "REV.": "0"}
    columns = "SIG.STR.,TOTAL STR.,TD,HEAD,BODY,LEG,DISTANCE,CLINCH,GROUND".split(",")
    return row | dict.fromkeys(columns, "3 of 7")


def tables(results, stats=(), profiles=None):
    return {
        "ufc_event_details.csv": [
            dict(EVENT=EVENT, URL="event/1", DATE="January 16, 2027", LOCATION="Dallas")
        ],
        "ufc_fighter_tott.csv": profiles or [profile("Al Alpha", "f/a"), profile("Bo Beta", "f/b")],
        "ufc_fight_results.csv": results,
        "ufc_fight_stats.csv": list(stats),
    }


def page(*pairs, title="UFC Fight Night: Alpha vs. Beta", announced="", day="2027|1|17"):
    bouts = "".join(
        f"{{{{MMAevent bout\n|Lightweight\n|[[{a}]] (c)\n|vs.\n|{b}\n|\n|\n|\n|\n}}}}\n"
        for a, b in pairs
    )
    text = f"{{{{Infobox MMA event\n|name={title}\n|date={{{{start date|{day}}}}}\n}}}}\n{bouts}"
    return {
        "id": 7,
        "title": title,
        "text": f"{text}== Announced bouts ==\n{announced}\n== See also ==\n",
    }


def load_page(session, *pairs, **options):
    upcoming.load(session, [page(*pairs, **options)], today=date(2027, 1, 1))


def counts(session):
    return [
        session.scalar(select(func.count()).select_from(m))
        for m in (Event, Fighter, Fight, FightStats)
    ]


def statuses(session):
    names = {f.id: f.name for f in session.scalars(select(Fighter))}
    return {
        frozenset((names[f.fighter_a_id], names.get(f.fighter_b_id, "TBD"))): f.status
        for f in session.scalars(select(Fight))
    }


def test_history_is_idempotent_and_reads_the_fight(session):
    bout = "Bo Beta vs. Al Alpha"
    data = tables([result(bout, "x/1", "L/W")], [stat(bout, "Al Alpha"), stat(bout, "Bo Beta")])
    history.load(session, data)
    before = counts(session)
    history.load(session, data)
    assert counts(session) == before == [1, 2, 1, 2]

    fight = session.scalars(select(Fight)).one()
    assert session.get(Fighter, fight.winner_id).name == "Al Alpha"
    assert fight.fighter_a_id < fight.fighter_b_id
    assert (fight.scheduled_rounds, fight.end_round) == (5, 1)
    stats = session.scalars(select(FightStats)).first()
    assert (stats.sig_landed, stats.sig_attempted, stats.control_seconds) == (3, 7, 65)


@pytest.mark.parametrize(
    ("outcome", "method"),
    [("W/L", "DQ"), ("NC/NC", "Overturned"), ("D/D", "Decision - Majority")],
)
def test_no_winner(session, outcome, method):
    history.load(session, tables([result("Al Alpha vs. Bo Beta", "x/1", outcome, METHOD=method)]))
    fight = session.scalars(select(Fight)).one()
    assert (fight.winner_id, fight.status, fight.method) == (None, "completed", method)


def test_renamed_event_does_not_duplicate_fights(session):
    rows = [
        result("Al Alpha vs. Bo Beta", "x/1"),
        result("Al Alpha vs. Bo Beta", "x/1", event="Old name"),
    ]
    history.load(session, tables(rows))
    assert counts(session)[2] == 1


def test_same_pair_twice_in_one_night_keeps_both_fights(session):
    bout = "Al Alpha vs. Bo Beta"
    rows = [result(bout, "x/1", "NC/NC"), result(bout, "x/2")]
    history.load(session, tables(rows, [stat(bout, "Al Alpha")]))
    assert counts(session)[2:] == [2, 0]  # the statistics cannot be told apart


def test_fighter_without_a_profile_keeps_the_fight_and_later_gets_the_profile(session):
    rows = [result("Al Alpha vs. Tina Black", "x/1")]
    history.load(session, tables(rows))
    history.load(session, tables(rows))
    tina = session.scalars(select(Fighter).where(Fighter.name == "Tina Black")).one()
    assert tina.ufcstats_url is None

    profiles = [profile("Al Alpha", "f/a"), profile("Tina Black", "f/t")]
    history.load(session, tables(rows, profiles=profiles))
    assert tina.ufcstats_url == "f/t"
    assert session.scalar(select(func.count()).where(Fighter.name == "Tina Black")) == 1


def test_replaced_opponent_and_return_to_the_card(session):
    load_page(session, ("A", "B"), ("C", "D"))
    load_page(session, ("A", "X"), ("C", "D"))
    assert statuses(session) == {
        frozenset("AB"): "cancelled",
        frozenset("AX"): "scheduled",
        frozenset("CD"): "scheduled",
    }
    before = counts(session)
    load_page(session, ("D", "C"), ("B", "A"))
    assert counts(session) == before
    assert statuses(session)[frozenset("AB")] == "scheduled"
    assert statuses(session)[frozenset("AX")] == "cancelled"


def test_tbd_opponent_is_kept_and_then_named(session):
    load_page(session, ("Z", "Y"), ("TBD", "B"))
    load_page(session, ("Z", "Y"), ("B", "TBA"))
    assert statuses(session)[frozenset(("B", "TBD"))] == "scheduled"
    load_page(session, ("Z", "Y"), ("B", "C"))
    assert statuses(session) == {frozenset("ZY"): "scheduled", frozenset("BC"): "scheduled"}


def test_announced_bouts_and_road_to_ufc_finals(session):
    announced = (
        "*[[Road to UFC Season 5]] Flyweight final: [[C (fighter)|C]] vs. D<ref name='x'/>\n"
        "* Women's Strawweight bout: E vs. F<ref>{{Cite web|title=E vs. F: preview}}</ref>"
    )
    load_page(session, ("A", "B"), announced=announced)
    rows = {f.weight_class: f for f in session.scalars(select(Fight))}
    assert {c: f.is_road_to_ufc for c, f in rows.items()} == {
        "Lightweight": False,
        "Flyweight": True,
        "Women's Strawweight": False,
    }
    assert (rows["Lightweight"].scheduled_rounds, rows["Flyweight"].scheduled_rounds) == (5, None)
    assert set(session.scalars(select(Fighter.name))) == set("ABCDEF")


def test_renamed_page_is_the_same_event(session):
    load_page(session, ("A", "B"), title="UFC Fight Night: Bonfim vs. Brady")
    load_page(session, ("A", "B"), title="UFC Fight Night: Brady vs. Bonfim", day="2027|1|24")
    event = session.scalars(select(Event)).one()
    assert (event.name, event.event_date) == (
        "UFC Fight Night: Brady vs. Bonfim",
        date(2027, 1, 24),
    )


@pytest.mark.parametrize("broken", [{}, {"day": "soon"}, {"announced": "* something odd"}])
def test_empty_or_broken_page_keeps_the_saved_card(session, broken):
    load_page(session, ("A", "B"))
    load_page(session, **broken)
    assert statuses(session) == {frozenset("AB"): "scheduled"}


def test_events_beyond_the_window_are_ignored(session):
    load_page(session, ("A", "B"), day="2027|3|20")
    assert counts(session) == [0, 0, 0, 0]


def test_event_postponed_beyond_the_window_is_updated(session):
    load_page(session, ("A", "B"))
    load_page(session, ("A", "B"), day="2027|3|20")
    assert session.scalars(select(Event.event_date)).one() == date(2027, 3, 20)


def test_rate_limit_is_waited_out(monkeypatch):
    waits = []
    monkeypatch.setattr(upcoming.time, "sleep", waits.append)
    good = {"pageid": 7, "title": "T", "revisions": [{"slots": {"main": {"content": "text"}}}]}
    answers = [
        httpx.Response(429, headers={"retry-after": "3"}),
        httpx.Response(200, json={"query": {"pages": [good]}}),
    ]
    transport = httpx.MockTransport(lambda request: answers.pop(0))
    with httpx.Client(transport=transport) as client:
        assert upcoming.fetch(client, ["T"]) == [{"id": 7, "title": "T", "text": "text"}]
    assert waits == [3]


def test_results_complete_the_announced_card(session):
    load_page(session, ("Al Alpha", "Bo Beta"), ("Al Alpha", "Cy Gone"), ("Bo Beta", "TBD"))
    event = session.scalars(select(Event)).one()
    history.load(session, tables([result("Bo Beta vs. Al Alpha", "x/1")]))
    session.expire_all()
    assert counts(session)[:3] == [1, 3, 3]
    assert (event.status, event.name, event.event_date) == ("completed", EVENT, date(2027, 1, 16))
    after = {
        frozenset(("Al Alpha", "Bo Beta")): "completed",
        frozenset(("Al Alpha", "Cy Gone")): "cancelled",
        frozenset(("Bo Beta", "TBD")): "cancelled",
    }
    assert statuses(session) == after
    load_page(session, ("Al Alpha", "Bo Beta"))
    assert statuses(session) == after


def test_namesake_from_another_weight_is_not_merged(session):
    heavy = [profile("Al Alpha", "f/a", weight="265 lbs."), profile("Bo Beta", "f/b")]
    history.load(session, tables([], profiles=heavy))
    load_page(session, ("Al Alpha", "Bo Beta"), day="2027|1|23")
    load_page(session, ("Al Alpha", "Bo Beta"), day="2027|1|23")
    assert session.scalar(select(func.count()).where(Fighter.name == "Al Alpha")) == 2
