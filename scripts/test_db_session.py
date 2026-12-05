from sqlalchemy import text
from sqlmodel import Session

from app.db.database import engine


def test_session():
    with Session(engine) as session:

        result = session.exec(
            text("SELECT current_database(), current_user")
        ).one()

        print("Session created successfully")
        print("Database:", result[0])
        print("User:", result[1])

        print("Pool during session:")
        print(engine.pool.status())

    print("\nPool after session cleanup:")
    print(engine.pool.status())


if __name__ == "__main__":
    try:
        test_session()
    finally:
        engine.dispose()