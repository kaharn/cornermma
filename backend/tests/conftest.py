import os

import psycopg
import pytest

# Set before app.db is imported, so that tests can never touch the development database.
ADMIN_URL = os.environ.get(
    "TEST_ADMIN_URL", "postgresql://cornermma:cornermma@localhost:5432/postgres"
)
TEST_DB = "cornermma_test"
os.environ["DATABASE_URL"] = ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB


@pytest.fixture(scope="session")
def database():
    from alembic import command
    from alembic.config import Config

    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", [TEST_DB]).fetchone():
            admin.execute(f"CREATE DATABASE {TEST_DB}")
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture
def session(database):
    from app.db import Session

    with Session() as session:
        yield session
        session.rollback()
