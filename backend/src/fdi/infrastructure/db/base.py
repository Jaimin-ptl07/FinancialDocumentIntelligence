"""The declarative base every ORM class derives from. It carries no naming convention:
constraint names are spelled out on the models, so the metadata is what it was before the
restructure."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass
