from dataclasses import dataclass, field
from typing import Any

# So that we can queue some metadata in `item`
# https://docs.python.org/3/library/queue.html#queue.PriorityQueue
#
@dataclass(order=True)
class PrioritizedItem:
    priority: int
    item: Any=field(compare=False)

    def __post_init__(self):
        # Every job has an ID of its own, from the moment it is queued: what the worker logs it by and what a
        # notification made by it is stamped with. One that is put back in line (deferred) keeps it.
        if isinstance(self.item, dict) and not self.item.get('job_id'):
            import secrets
            self.item['job_id'] = secrets.token_hex(6)
