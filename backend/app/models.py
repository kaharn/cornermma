from datetime import date, datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    MetaData,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {
        datetime: DateTime(timezone=True),
        dict: JSON().with_variant(JSONB(), "postgresql"),
    }

    id: Mapped[int] = mapped_column(primary_key=True)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (CheckConstraint("status IN ('scheduled', 'completed')", name="status"),)

    name: Mapped[str]
    # Only the date is known, in the local time of the venue.
    event_date: Mapped[date] = mapped_column(index=True)
    location: Mapped[str | None]
    status: Mapped[str]
    ufcstats_url: Mapped[str | None] = mapped_column(unique=True)
    wiki_page_id: Mapped[int | None] = mapped_column(unique=True)
    updated_at: Mapped[datetime]


class Fighter(Base):
    __tablename__ = "fighters"

    name: Mapped[str] = mapped_column(index=True)
    height_cm: Mapped[float | None]
    reach_cm: Mapped[float | None]
    weight_lbs: Mapped[int | None]
    stance: Mapped[str | None]
    birth_date: Mapped[date | None]
    ufcstats_url: Mapped[str | None] = mapped_column(unique=True)
    feature_vector: Mapped[dict | None]


class FighterAlias(Base):
    __tablename__ = "fighter_aliases"
    __table_args__ = (UniqueConstraint("alias", "fighter_id"),)

    fighter_id: Mapped[int] = mapped_column(ForeignKey("fighters.id"))
    alias: Mapped[str]
    source: Mapped[str]


class Fight(Base):
    __tablename__ = "fights"
    __table_args__ = (
        # The source lists the winner first more often, so its order must not be stored.
        CheckConstraint("fighter_a_id < fighter_b_id", name="fighter_order"),
        CheckConstraint("status IN ('scheduled', 'completed', 'cancelled')", name="status"),
        CheckConstraint("status <> 'completed' OR fighter_b_id IS NOT NULL", name="opponent"),
        CheckConstraint("winner_id IN (fighter_a_id, fighter_b_id)", name="winner"),
        # Completed fights are exempt: one 1997 tournament had the same pair twice in a night.
        Index(
            "uq_fights_announced_pair",
            "event_id",
            "fighter_a_id",
            "fighter_b_id",
            unique=True,
            postgresql_where=text("ufcstats_url IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
    )

    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    fighter_a_id: Mapped[int] = mapped_column(ForeignKey("fighters.id"), index=True)
    # NULL while the opponent is to be determined
    fighter_b_id: Mapped[int | None] = mapped_column(ForeignKey("fighters.id"), index=True)
    winner_id: Mapped[int | None] = mapped_column(ForeignKey("fighters.id"))
    weight_class: Mapped[str | None]
    scheduled_rounds: Mapped[int | None]
    method: Mapped[str | None]
    end_round: Mapped[int | None]
    end_time: Mapped[str | None]
    is_road_to_ufc: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str]
    ufcstats_url: Mapped[str | None] = mapped_column(unique=True)

    event: Mapped[Event] = relationship()


class FightStats(Base):
    __tablename__ = "fight_stats"
    __table_args__ = (UniqueConstraint("fight_id", "fighter_id", "round"),)

    fight_id: Mapped[int] = mapped_column(ForeignKey("fights.id"))
    fighter_id: Mapped[int] = mapped_column(ForeignKey("fighters.id"), index=True)
    round: Mapped[int]
    knockdowns: Mapped[int]
    sig_landed: Mapped[int]
    sig_attempted: Mapped[int]
    total_landed: Mapped[int]
    total_attempted: Mapped[int]
    td_landed: Mapped[int]
    td_attempted: Mapped[int]
    sub_attempts: Mapped[int]
    reversals: Mapped[int]
    control_seconds: Mapped[int | None]
    head_landed: Mapped[int]
    head_attempted: Mapped[int]
    body_landed: Mapped[int]
    body_attempted: Mapped[int]
    leg_landed: Mapped[int]
    leg_attempted: Mapped[int]
    distance_landed: Mapped[int]
    distance_attempted: Mapped[int]
    clinch_landed: Mapped[int]
    clinch_attempted: Mapped[int]
    ground_landed: Mapped[int]
    ground_attempted: Mapped[int]


class NewsItem(Base):
    __tablename__ = "news_items"
    __table_args__ = (CheckConstraint("kind IN ('news', 'post')", name="kind"),)

    url: Mapped[str] = mapped_column(unique=True)
    title: Mapped[str]
    source: Mapped[str]
    kind: Mapped[str]
    published_at: Mapped[datetime] = mapped_column(index=True)
    cited_source: Mapped[str | None]
    summary: Mapped[str | None]


class NewsSignal(Base):
    __tablename__ = "news_signals"
    __table_args__ = (
        UniqueConstraint(
            "news_item_id", "fighter_id", "event_type", postgresql_nulls_not_distinct=True
        ),
    )

    news_item_id: Mapped[int] = mapped_column(ForeignKey("news_items.id"))
    fighter_id: Mapped[int] = mapped_column(ForeignKey("fighters.id"), index=True)
    sentiment: Mapped[str]
    event_type: Mapped[str | None]
    score: Mapped[float]


class ModelVersion(Base):
    __tablename__ = "model_versions"
    __table_args__ = (
        Index(
            "uq_model_versions_active", "is_active", unique=True, postgresql_where=text("is_active")
        ),
    )

    kind: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    weights: Mapped[bytes] = mapped_column(LargeBinary)
    metrics: Mapped[dict]
    is_active: Mapped[bool]


class Prediction(Base):
    __tablename__ = "predictions"

    fight_id: Mapped[int] = mapped_column(ForeignKey("fights.id"), unique=True)
    model_version_id: Mapped[int] = mapped_column(ForeignKey("model_versions.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    p_a_stats: Mapped[float]
    p_a_final: Mapped[float]
    method_probs: Mapped[dict]
    factors: Mapped[dict]
    news_shifts: Mapped[dict]
    frozen_at: Mapped[datetime | None]
