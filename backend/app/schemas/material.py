from pydantic import BaseModel, field_validator

class MaterialBase(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        # Reject blank or whitespace-only names: store the trimmed value.
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("name must not be blank")
        return trimmed

class MaterialCreate(MaterialBase): 
    pass 

class MaterialRead(MaterialBase):
    id: int 

    model_config = {
        "from_attributes": True 
    }