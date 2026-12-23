from pydantic import BaseModel, model_validator

# What the client sends for one address. No id, no client_id: id is DB-assigned,
# and client_id is wired by the backend from the parent.
class ClientAddressCreate(BaseModel):
    street: str 
    street_line2: str | None = None 
    city: str 
    state: str 
    zip: str 

    @model_validator(mode="after")
    def _not_entirely_blank(self):
        # An address blank in every field is meaningless — reject it. A partial
        # address (e.g. no second line) is still fine.
        parts = [self.street, self.street_line2, self.city, self.state, self.zip]
        if not any((p or "").strip() for p in parts):
            raise ValueError("address must not be entirely blank")
        return self

# What the API returns for one address — adds the DB id.
class ClientAddressRead(BaseModel):
    id: int 
    street: str 
    street_line2: str | None = None 
    city: str 
    state: str 
    zip: str 

    model_config = {
        "from_attributes": True
    }