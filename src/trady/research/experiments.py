"""Versuche mitzaehlen: je mehr Varianten getestet wurden, desto hoeher die Huerde."""

from __future__ import annotations

from trady.core.money import jsonable

import json
import math
from trady.core.db import Connection
from statistics import NormalDist

from trady.core.db import now_ms


def record_experiment(conn: Connection, *, strategy: str, params: dict, variant_key: str, kind: str,
                      data_from: int | None, data_to: int | None, metrics: dict, flags: list[str]) -> int:
    cur = conn.execute(
        "INSERT INTO experiments (ts, strategy, params_json, variant_key, kind, data_from, data_to, metrics_json, flags_json)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (now_ms(), strategy, json.dumps(params, sort_keys=True), variant_key, kind, data_from, data_to,
         json.dumps(metrics, default=jsonable), json.dumps(flags)),
    )
    new_id = int(cur.fetchone()[0])
    conn.commit()
    return new_id


def count_variants(conn: Connection, strategy: str | None = None) -> int:
    """Anzahl verschiedener getesteter Varianten (Strategie + Parameter + Maerkte)."""
    if strategy:
        row = conn.execute("SELECT COUNT(DISTINCT variant_key) FROM experiments WHERE strategy = ?", (strategy,))
    else:
        row = conn.execute("SELECT COUNT(DISTINCT variant_key) FROM experiments")
    return int(row.fetchone()[0])


def sharpe_hurdle(n_variants: int, years: float, alpha: float = 0.05) -> float:
    """Sharpe Ratio, die ein Ergebnis mindestens braucht, um bei ``n_variants`` Versuchen kein Zufall zu sein.

    Die geschaetzte Sharpe Ratio einer wertlosen Strategie streut ueber ``years``
    Jahre mit etwa 1/sqrt(years). Bei N Versuchen wird die Irrtumsschwelle durch
    N geteilt (Bonferroni). Bewusst einfach und eher streng.
    """
    if years <= 0:
        return math.inf
    n = max(1, n_variants)
    z = NormalDist().inv_cdf(1 - alpha / n)
    return z / math.sqrt(years)
