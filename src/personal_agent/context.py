from pydantic import BaseModel, ConfigDict


class UserContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: str
    is_owner: bool = False
