from pydantic import BaseModel, field_validator

from schemas.client_address import ClientAddressCreate, ClientAddressRead

# Create/edit body: the client's own fields plus its list of addresses,
# nested — same "parent carries its children" shape as InvoiceCreate.
class ClientCreate(BaseModel):
    name: str
    phone: str | None = None 
    email: str | None = None

    addresses: list[ClientAddressCreate] = []

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        # Reject blank or whitespace-only names: store the trimmed value.
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("name must not be blank")
        return trimmed

# Full read: client fields, the DB id, and the addresses nested back out.
class ClientRead(BaseModel):
    id: int
    name: str
    phone: str | None = None
    email: str | None = None

    addresses: list[ClientAddressRead] = []

    model_config = {
        "from_attributes": True
    }