from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession 
from models.number_counter import NumberCounter

# Allocate the next per-year sequence number for a document kind ("estimate" or
# "invoice"), formatted as "<year><3-digit sequence>" (e.g. "2026013").
#
# Backed by the persistent number_counters row rather than max+1 of the live
# rows, so a number is NEVER reused after a document is deleted. The
# INSERT ... ON CONFLICT DO UPDATE ... RETURNING is one atomic statement that
# locks the counter row until the surrounding transaction commits, so two
# concurrent sends can't be handed the same number either.
async def next_number(db: AsyncSession, kind: str, year: int) -> str:
    name = f"{kind}:{year}"
    stmt = (
        pg_insert(NumberCounter)
        .values(name=name, value=1)
        .on_conflict_do_update(
            index_elements=["name"],
            set_={"value": NumberCounter.value + 1},
        )
        .returning(NumberCounter.value)
    )
    result = await db.execute(stmt)
    sequence = result.scalar_one()
    return f"{year}{sequence:03d}"