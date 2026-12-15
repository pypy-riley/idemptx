"""A model named Item, as one module of an app has: tests.second_models has another one of that name."""

from pydantic import BaseModel


class Item(BaseModel):
    a: int
