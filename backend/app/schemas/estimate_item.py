from pydantic import BaseModel, Field, field_validator

# What the client sends for ONE line when creating/editing an estimate.
# No id and no estimate_id: the id is DB-assigned, and the estimate_id is set
# by the backend from the parent (the client never wires up the link itself).
class EstimateItemCreate(BaseModel):
    name: str
    description: str | None = None 
    unit_price: float = Field(ge=0)     # a $0 line is allowed; negatives are not
    quantity: int = Field(gt=0)         # must be at least 1

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        # Reject blank or whitespace-only names; store the trimmed value
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("Name must not be blank")
        return trimmed

# What the API returns for one line. Adds the DB-assigned id, plus a COMPUTED
# line_total the client never sends — see the note below on why it's here.
class EstimateItemRead(BaseModel):
    id: int 
    name: str 
    description: str | None = None
    unit_price: float 
    quantity: int 

    # Not a stored column — computed on the way out (unit_price * quantity)
    # so the frontend gets the line total without doing the math itself.
    line_total: float 

    model_config = {
        "from_attributes": True
    }