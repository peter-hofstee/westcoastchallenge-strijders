"""Validate the one shared team position without Home Assistant dependencies."""

import math
import re
from typing import TypedDict


NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,19}"


class Position(TypedDict, total=False):
    name: str
    role: str
    id: str
    latitude: float
    longitude: float
    accuracy: float
    at: int
    course: str
    speed: float
    simulated_at: int


def number(value: object, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError("Expected a numeric location field.")
    if not minimum <= value <= maximum or not math.isfinite(value):
        raise ValueError("Location field outside its allowed range.")
    return float(value)


def validate_position(data: object) -> Position:
    if not isinstance(data, dict):
        raise ValueError("Expected a location object.")
    identifier = data.get("id")
    at = data.get("at")
    course = data.get("course")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", identifier):
        raise ValueError("Invalid update identifier.")
    if isinstance(at, bool) or not isinstance(at, int) or at <= 0:
        raise ValueError("Invalid GPS timestamp.")
    if course not in ("hele", "halve"):
        raise ValueError("Invalid course.")
    position = Position(
        id=identifier,
        latitude=number(data.get("latitude"), -90, 90),
        longitude=number(data.get("longitude"), -180, 180),
        accuracy=number(data.get("accuracy"), 0, 10000),
        at=at,
        course=course,
        speed=number(data.get("speed"), 1, 30),
    )
    name = data.get("name")
    if name is not None:
        if not isinstance(name, str) or not re.fullmatch(NAME_PATTERN, name):
            raise ValueError("Invalid name.")
        position["name"] = name
    role = data.get("role")
    if role is not None:
        if role != "supporter" or "name" not in position:
            raise ValueError("Invalid role.")
        position["role"] = role
    simulated_at = data.get("simulated_at")
    if simulated_at is not None:
        if isinstance(simulated_at, bool) or not isinstance(simulated_at, int) or simulated_at <= 0 or role == "supporter":
            raise ValueError("Invalid simulation timestamp.")
        position["simulated_at"] = simulated_at
    return position
