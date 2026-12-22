from pathlib import Path

import yaml
from pydantic import BaseModel


class Metric(BaseModel):
    description: str
    expression: str
    table: str
    time_field: str
    filter: str


def load_metrics() -> dict[str, Metric]:
    path = Path(__file__).with_name("metrics.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {name: Metric.model_validate(value) for name, value in data.items()}
