from functools import lru_cache
from pathlib import Path

import yaml


@lru_cache(maxsize=1)
def aliases():
    data = yaml.safe_load(Path(__file__).with_suffix(".yaml").read_text(encoding="utf-8"))
    index = {}
    for name, terms in data.items():
        for term in [name, *terms]:
            key = term.strip().casefold()
            if not key or index.setdefault(key, name) != name:
                raise ValueError(f"业务词典存在空白或冲突的术语 {term!r}")
    return index


def lookup_term(term, metrics):
    key = term.strip().casefold()
    name = aliases().get(key, key)
    if name not in metrics:
        return None
    return {"name": name, **metrics[name].model_dump()}
