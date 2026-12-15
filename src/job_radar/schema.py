"""Normalised schema of an offer. Every source produces `Job` and nothing else enters the database."""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

WORK_MODES = ("remote", "hybrid", "onsite", "unknown")
SCHEDULES = ("part_time", "full_time", "unknown")


@dataclass
class Job:
    id_hash: str                  # normalised company + title + location: the same offer in two sources = same id
    title: str
    company: str
    location: str
    work_mode: str                # remote | hybrid | onsite | unknown
    schedule: str                 # part_time | full_time | unknown
    weekly_hours: int | None
    salary_min: float | None
    salary_max: float | None
    salary_currency: str | None   # EUR, USD…
    salary_period: str | None     # year | month | hour
    description: str
    source: str                   # linkedin_email, greenhouse, lever…
    source_id: str                # id of the offer in its source
    url: str                      # canonical URL, without tracking parameters
    complete: bool                # False if there is only title/company/location (email alerts)
    posted_at: datetime | None = None
    ingested_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self):
        if self.work_mode not in WORK_MODES:
            raise ValueError(f"invalid work_mode: {self.work_mode}")
        if self.schedule not in SCHEDULES:
            raise ValueError(f"invalid schedule: {self.schedule}")
        if not self.title or not self.url or not self.id_hash:
            raise ValueError("title, url and id_hash are required")

    def to_row(self) -> dict:
        return asdict(self)


COLUMNS = list(Job.__dataclass_fields__)
