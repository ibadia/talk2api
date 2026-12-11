from typing import TypedDict


class CoreApiResponse(TypedDict):
    message: str
    data: dict
    error: dict
