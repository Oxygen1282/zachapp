from sqlalchemy import Column, String, Integer
from db.database import Base 

# A persistent per-year sequence counter, one row per document kind per year
# (e.g. name "estimate:2026", "invoice:2026"). Document numbers are drawn from
# here instead of max+1 of the live rows, so a number is never reused after a
# document is deleted, and the atomic increment serializes concurrent sends.
class NumberCounter(Base):
    __tablename__ = "number_counters"

    name = Column(String, primary_key=True)

    # The highest sequence issued so far for this name. Only ever increments.
    value = Column(Integer, nullable=False, default=0)

    