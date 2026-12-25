import argparse
import logging

from sqlalchemy import func, select

from app.db import Session
from app.models import Event, Fight, Fighter, FighterAlias, FightStats
from ingest import history, upcoming

SOURCES = {"history": history, "upcoming": upcoming}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="ingest")
    parser.add_argument("source", choices=SOURCES)
    source = SOURCES[parser.parse_args().source]
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    data = source.download()
    with Session.begin() as session:
        source.load(session, data)
        for model in (Event, Fighter, FighterAlias, Fight, FightStats):
            print(model.__tablename__, session.scalar(select(func.count()).select_from(model)))
        if source is upcoming:
            upcoming.report(session)
