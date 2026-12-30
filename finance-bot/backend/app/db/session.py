from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker


def make_sessions(url: str, **kwargs) -> sessionmaker:
    engine = create_engine(url, **kwargs)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _fk(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")

    return sessionmaker(engine, expire_on_commit=False)
