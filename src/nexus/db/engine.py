from sqlalchemy import Engine, create_engine


def make_engine(url: str) -> Engine:
    """Engine com sessões sempre em UTC; pool_pre_ping evita conexões mortas."""
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"init_command": "SET time_zone = '+00:00'"},
    )
