"""A model named Item, as one module of an app has: tests.first_models has another one of that name."""

from pydantic import BaseModel


class Item(BaseModel):
    b: int
