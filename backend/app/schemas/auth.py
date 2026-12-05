from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserSummary(BaseModel):
    id: int
    username: str
    display_name: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserSummary


class AuthMeResponse(BaseModel):
    id: int
    username: str
    display_name: str
    default_ledger_id: int | None
    account_count: int
    category_count: int


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class DeviceLoginRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)


class TrustDeviceRequest(BaseModel):
    device_id: str = Field(min_length=4, max_length=128)
    label: str = Field(default="Android", max_length=64)
