from pydantic import BaseModel, EmailStr, Field, field_validator
from typing import Literal 

def _require_non_blank(v: str) -> str:
    # Reject blank or whitespace-only; return the trimmed value.
    trimmed = v.strip()
    if not trimmed:
        raise ValueError("must not be blank")
    return trimmed

class UserCreate(BaseModel):
    name: str
    permissions: Literal["Owner", "Manager", "Employee"]
    email: EmailStr
    password: str       # plaintext IN (we hash it); never stored as-is
    pay_type: Literal["Hourly", "Salary"] | None = None 
    pay_rate: float | None = Field(default=None, ge=0)     # 0 is allowed; negatives are not

    @field_validator("name")
    @classmethod 
    def _name_not_blank(cls, v: str) -> str:
        return _require_non_blank(v)

    @field_validator("password")
    @classmethod
    def _password_not_blank(cls, v: str) -> str:
        # A new user needs a real password — blank or spaces-only is rejected.
        # (Not trimmed: the password's own characters are kept as sent.)
        if not v.strip():
            raise ValueError("password must not be blank")
        return v

class UserUpdate(BaseModel):
    name: str
    permissions: Literal["Owner", "Manager", "Employee"]
    email: EmailStr 
    password: str | None = None     # None/blank = keep existing password
    pay_type: Literal["Hourly", "Salary"] | None = None 
    pay_rate: float | None = Field(default=None, ge=0)  # 0 is allowed, negatives are not

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        return _require_non_blank(v)

class UserRead(BaseModel):
    id: int
    name: str 
    permissions: str 
    email: str 
    pay_type: str | None = None 
    pay_rate: float | None = None 
    is_active: bool
    # NOTE: no password field. the hash NEVER goes out over the API.

    model_config = {
        "from_attributes": True
    }

class LoginRequest(BaseModel):
    email: str 
    password: str 

class TokenResponse(BaseModel):
    access_token: str 
    token_type: str = "bearer"
    permissions: str        # so the frontend knows which UI to show
    name: str 

class DeleteUserRequest(BaseModel):
    password: str       # the OWNER's password, re-verified before deleting 

# Minimal user info for assignment dropdowns / name display. No pay/email/hash.
class UserAssignable(BaseModel):
    id: int
    name: str
    permissions: str 

    model_config = {
        "from_attributes": True
    }