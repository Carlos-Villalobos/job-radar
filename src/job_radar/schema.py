"""Esquema normalizado de una oferta. Todas las fuentes producen `Job` y nada más entra a la base."""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

WORK_MODES = ("remote", "hybrid", "onsite", "unknown")
SCHEDULES = ("part_time", "full_time", "unknown")


@dataclass
class Job:
    id_hash: str                  # empresa + título + ubicación normalizados: la misma oferta en dos fuentes = mismo id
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
    source_id: str                # id de la oferta en su fuente
    url: str                      # URL canónica, sin parámetros de seguimiento
    complete: bool                # False si solo hay título/empresa/ubicación (alertas por correo)
    posted_at: datetime | None = None
    ingested_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self):
        if self.work_mode not in WORK_MODES:
            raise ValueError(f"work_mode inválido: {self.work_mode}")
        if self.schedule not in SCHEDULES:
            raise ValueError(f"schedule inválido: {self.schedule}")
        if not self.title or not self.url or not self.id_hash:
            raise ValueError("title, url e id_hash son obligatorios")

    def to_row(self) -> dict:
        return asdict(self)


COLUMNS = list(Job.__dataclass_fields__)
