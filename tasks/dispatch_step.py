"""One step a person took on a dispatch job, as `dispatch m68` and the nightly report count it. No tasks imports, so either may load first."""

from dataclasses import dataclass, field
from typing import List


@dataclass
class Step:
    item: str
    kind: str
    sources: List[str] = field(default_factory=list)
    why: str = ""

    def text(self) -> str:
        return f"{self.kind} ({'+'.join(self.sources)}{': ' + self.why if self.why else ''})"
