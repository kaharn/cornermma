import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

LOCAL_URL = "postgresql://cornermma:cornermma@localhost:5432/cornermma"


def database_url() -> str:
    url = os.environ.get("DATABASE_URL") or LOCAL_URL
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


engine = create_engine(database_url())
Session = sessionmaker(engine)
