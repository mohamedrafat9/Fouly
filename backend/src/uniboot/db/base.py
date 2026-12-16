from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Deterministic constraint names keep Alembic diffs reviewable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# Import model modules so `Base.metadata` is complete for Alembic and tests.
# Base is already defined at this point, so the circular import is safe.
from uniboot.academic import models as _academic_models  # noqa: E402, F401
from uniboot.chat import models as _chat_models  # noqa: E402, F401
from uniboot.rag import models as _rag_models  # noqa: E402, F401
