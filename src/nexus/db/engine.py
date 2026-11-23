from sqlalchemy import Engine, create_engine


def make_engine(
    url: str, *, local_infile: bool = False, pool_size: int = 5, max_overflow: int = 10
) -> Engine:
    """Engine com sessões sempre em UTC; pool_pre_ping evita conexões mortas.

    `local_infile=True` habilita LOAD DATA LOCAL INFILE no cliente (o servidor também precisa).
    """
    connect_args: dict[str, object] = {"init_command": "SET time_zone = '+00:00'"}
    if local_infile:
        connect_args["local_infile"] = True
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        connect_args=connect_args,
    )
