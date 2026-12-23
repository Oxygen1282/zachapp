from pydantic import BaseModel, Field, field_validator
from datetime import datetime 

# One employee's labor entry on a job.
# INPUT: client sends user_id + hours always. rate is sent back for EXISTING
# entries (already frozen) and OMITTED for NEW ones (backend looks it up and
# freezes). cost is never sent by the client — the backend computes it.
class EmployeeCostEntryInput(BaseModel):
    user_id: int
    hours: float = Field(ge=0)
    rate: float | None = Field(default=None, ge=0)       # present = keep frozen; absent = freeze fresh

# OUTPUT: the fully-resolved entry the backend returns/stores.
class EmployeeCostEntry(BaseModel):
    user_id: int
    name: str
    hours: float 
    rate: float 
    cost: float

class JobFinancesCreate(BaseModel):
    job_id: int 
    money_in: float = Field(ge=0)

    # Materials: unchanged name -> cost dict.
    materials_out: dict[str, float] = Field(default_factory=dict)

    # Employees: list of entries. Uses the INPUT shape (rate optional).
    employees_out: list[EmployeeCostEntryInput] = Field(default_factory=list)

    @field_validator("materials_out")
    @classmethod
    def _materials_not_negative(cls, v: dict[str, float]) -> dict[str, float]:
        # Material costs may be zero (a freebie) but never negative.
        if any(cost < 0 for cost in v.values()):
            raise ValueError("material costs must not be negative")
        return v

class JobFinancesUpdate(BaseModel):
    # Same editable fields as create, minus job_id (fixed by URL)
    money_in: float = Field(ge=0)

    materials_out: dict[str, float] = Field(default_factory=dict)
    employees_out: list[EmployeeCostEntryInput] = Field(default_factory=list)

    @field_validator("materials_out")
    @classmethod
    def _materials_not_negative(cls, v: dict[str, float]) -> dict[str, float]:
        # Material costs may be zero (a freebie) but never negative.
        if any(cost < 0 for cost in v.values()):
            raise ValueError("material costs must not be negative")
        return v

class JobFinancesRead(BaseModel):
    id: int 
    job_id: int

    money_in: float 

    materials_out: dict[str, float] = Field(default_factory=dict)
    employees_out: list[EmployeeCostEntry] = Field(default_factory=list)

    total_material_cost: float
    total_labor_cost: float

    job_profit: float

    last_modified: datetime | None = None

    model_config = {
        "from_attributes": True 
    }
