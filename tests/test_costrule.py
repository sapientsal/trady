"""Kostenregel: erwartete Kosten hoechstens 15 % des Trade-Risikos (Bauplan V1.1 final, B)."""

from decimal import Decimal as D

import pytest

from trady.core.costs import CostModel
from trady.research import costrule

EUR = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
USDC = CostModel("0.0005", "0.0005", "0.0005", "0.0003")


def test_round_trip_costs_by_hand():
    c = costrule.round_trip_costs(EUR)
    assert list(c.values()) == [D("0.0066"), D("0.0048"), D("0.0030")]
    assert list(costrule.round_trip_costs(USDC).values()) == [D("0.0026"), D("0.0018"), D("0.0010")]


def test_rule_counts_costs_as_part_of_the_risk():
    # Stop 2 %, Kosten 0,30 %: Risiko 2,30 %, Anteil 13,04 % -> erfuellt. Mit 0,48 %: 19,35 % -> nicht erfuellt.
    cases = {c.name: c for c in costrule.check("0.02", EUR)}
    both_limit = cases["Limit rein, Limit raus"]
    assert both_limit.risk == D("0.0230") and both_limit.ok and float(both_limit.share) == pytest.approx(0.0030 / 0.0230)
    stop_out = cases["Limit rein, Market raus (z. B. Stop)"]
    assert not stop_out.ok and float(stop_out.share) == pytest.approx(0.0048 / 0.0248)


def test_min_stop_is_exactly_the_boundary():
    for costs in (EUR, USDC, EUR.double_spread()):
        for case in costrule.check("0.01", costs):
            at = {c.name: c for c in costrule.check(case.min_stop, costs)}[case.name]
            below = {c.name: c for c in costrule.check(case.min_stop * D("0.999"), costs)}[case.name]
            assert at.ok and at.share == D("0.15") and not below.ok


def test_bad_input():
    with pytest.raises(ValueError):
        costrule.check("0", EUR)
    with pytest.raises(ValueError):
        costrule.check("0.01", EUR, "1.5")
