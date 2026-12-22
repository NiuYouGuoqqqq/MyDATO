from .metrics import load_metrics

TABLES = {"orders": {"id", "amount", "status", "paid_at"}}
RELATIONSHIPS: list[str] = []


def describe_catalog() -> str:
    tables = {name: sorted(columns) for name, columns in TABLES.items()}
    metrics = {name: metric.model_dump() for name, metric in load_metrics().items()}
    return f"Tables: {tables}\nRelationships: {RELATIONSHIPS}\nMetrics: {metrics}"
