from sqlalchemy import text

from app.db.database import engine


def test_connection():
    with engine.connect() as connection:
        result = connection.execute(
            text(
                "SELECT current_database(), current_user"
            )
        ).one()

        print("Database connection successful!")
        print("Database:", result[0])
        print("User:", result[1])

        print("Connection pool:", engine.pool.status())


if __name__ == "__main__":
    try:
        test_connection()
    finally:
        engine.dispose()