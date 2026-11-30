from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

CategoryType = Literal["expense", "income"]


class CategoryCreate(BaseModel):
    type: CategoryType
    name: str = Field(min_length=1, max_length=32)
    icon: str = Field(default="category", min_length=1, max_length=64)
    sort_order: int = 0

    @field_validator("name", "icon")
    @classmethod
    def strip_non_empty(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=32)
    icon: str | None = Field(default=None, min_length=1, max_length=64)
    sort_order: int | None = None
    is_archived: bool | None = None

    @field_validator("name", "icon")
    @classmethod
    def strip_optional_non_empty(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int | None
    type: CategoryType
    name: str
    icon: str
    sort_order: int
    is_archived: bool

    @computed_field
    @property
    def is_preset(self) -> bool:
        return self.user_id is None
