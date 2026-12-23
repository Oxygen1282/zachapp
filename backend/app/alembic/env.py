import asyncio
import os
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# --- App metadata + models -----------------------------------------------
from db.database import Base 
from models.job import Job                                  # noqa: F401
from models.job_finances import JobFinances                 # noqa: F401
from models.scheduled_job import ScheduledJob               # noqa: F401
from models.user import User                                # noqa: F401
from models.item import Item                                # noqa: F401
from models.invoice import Invoice                          # noqa: F401
from models.invoice_item import InvoiceItem                 # noqa: F401
from models.client import Client                            # noqa: F401
from models.client_address import ClientAddress             # noqa: F401
from models.tax_location import TaxLocation                 # noqa: F401
from models.material import Material                        # noqa: F401
from models.timesheet import Timesheet                      # noqa: F401
from models.estimate import Estimate                        # noqa: F401
from models.estimate_item import EstimateItem               # noqa: F401
from models.notification import Notification                # noqa: F401
from models.notification_read import NotificationRead       # noqa: F401
from models.number_counter import NumberCounter             # noqa: F401
# -------------------------------------------------------------------------

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Use the same DATABASE_URL the app uses (provided by docker-compose)
db_url = os.getenv("DATABASE_URL")
if db_url:
    config.set_main_option("sqlalchemy.url", db_url)

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:

    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:

    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:

    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
