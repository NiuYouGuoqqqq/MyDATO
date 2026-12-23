"""Trusted server policy. Never take roles or SQL fragments from a request."""
import hashlib
import json
import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .config import DatabaseSettings


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Filter(Strict):
    column: str = Field(min_length=1)
    values: list[str | int] = Field(min_length=1, max_length=500)


Grant = Filter | Literal["all"]


class User(Strict):
    token_env: str = Field(pattern=r"^DATA_AGENT_TOKEN_[A-Z0-9_]+$")
    roles: list[str] = Field(min_length=1)


class Policy(Strict):
    roles: dict[str, dict[str, Grant]] = Field(min_length=1)
    users: dict[str, User] = Field(min_length=1)


class ScopedDatabase(DatabaseSettings):
    grants: dict[str, list[Grant]]


def identities(path: Path, db: DatabaseSettings):
    policy = Policy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    env = {**dotenv_values(".env"), **os.environ}
    tokens = set()
    for rules in policy.roles.values():
        for table, rule in rules.items():
            if table not in db.allowed_columns or (
                rule != "all" and rule.column not in db.allowed_columns[table]
            ):
                raise ValueError("角色引用了白名单外的表或字段")
    for name, user in policy.users.items():
        token = env.get(user.token_env) or ""
        if (not name.strip() or len(token) < 24 or not token.isascii()
                or not token.isprintable() or " " in token or token in tokens):
            raise ValueError("用户或令牌无效，令牌必须唯一且至少 24 位")
        tokens.add(token)
        grants = {}
        for role in user.roles:
            if role not in policy.roles:
                raise ValueError("用户引用了未知角色")
            for table, rule in policy.roles[role].items():
                grants.setdefault(table, []).append(rule)
        allowed = {t: db.allowed_columns[t] for t in grants}
        scoped = ScopedDatabase(**{**db.model_dump(), "allowed_columns": allowed}, grants=grants)
        scope = json.dumps([name, user.roles, scoped.model_dump(mode="json", include={"grants"})],
                           sort_keys=True)
        yield SecretStr(token), "rbac:" + hashlib.sha256(scope.encode()).hexdigest(), scoped
