from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Change:
    path: tuple[str | int, ...]
    before: object
    after: object
    operation: Literal['set', 'delete']
