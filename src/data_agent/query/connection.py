from contextlib import contextmanager

import pymysql

from data_agent.config import DatabaseSettings


@contextmanager
def readonly_connection(settings: DatabaseSettings):
    timeout = settings.timeout_seconds
    with pymysql.connect(
        host=settings.host,
        port=settings.port,
        user=settings.user,
        password=settings.password.get_secret_value(),
        database=settings.database,
        charset="utf8mb4",
        connect_timeout=timeout,
        read_timeout=timeout + 1,
        write_timeout=timeout,
        autocommit=True,
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION MAX_EXECUTION_TIME = %s", (timeout * 1000,))
            cursor.execute("START TRANSACTION READ ONLY")
        # Closing this dedicated connection also ends the read-only transaction.
        yield connection
