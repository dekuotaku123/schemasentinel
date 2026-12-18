from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

# A live-mode investigation keeps its session's transaction open while it waits for the language model, and a local model can
# take minutes per answer. The idle-in-transaction limit is therefore tied to the job time limit (a job never legitimately idles
# longer than it may run); a fixed 60 s limit made slow-model live runs fail with IdleInTransactionSessionTimeout.
DEFAULT_IDLE_TX_TIMEOUT_MS = 900_000


def make_engine(url: str, *, idle_in_transaction_timeout_ms: int = DEFAULT_IDLE_TX_TIMEOUT_MS) -> Engine:
    idle = max(60_000, int(idle_in_transaction_timeout_ms))
    return create_engine(url, pool_size=5, max_overflow=5, pool_pre_ping=True, pool_recycle=1800,
                         connect_args={"options": f"-c statement_timeout=30000 -c lock_timeout=10000 -c idle_in_transaction_session_timeout={idle}"})


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False, autoflush=False)
