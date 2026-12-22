"""Core contract and statistical-method tests for the simulation pipeline."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ab_experiment import analyze as analyze_ab  # noqa: E402
from ab_experiment import holm_adjust  # noqa: E402
from ab_experiment_simulate import (  # noqa: E402
    N_PER_GROUP,
    OUTPUT_COLUMNS as AB_COLUMNS,
    generate_data as generate_ab_data,
)
from funnel_analysis import analyze_funnel  # noqa: E402
from funnel_analysis_simulate import (  # noqa: E402
    FUNNEL_COLUMNS,
    FUNNEL_STAGES,
    RETENTION_EVENT,
    REWARD_TYPES,
    generate_funnel_events,
)


@pytest.fixture(scope="module")
def ab_users() -> pd.DataFrame:
    return generate_ab_data()


@pytest.fixture(scope="module")
def funnel_events() -> pd.DataFrame:
    return generate_funnel_events()


def test_holm_reference_values() -> None:
    adjusted = holm_adjust({1: 0.01, 2: 0.02, 3: 0.03, 4: 0.04, 5: 0.05})
    assert [round(adjusted[i], 4) for i in range(1, 6)] == [
        0.05,
        0.08,
        0.09,
        0.09,
        0.09,
    ]


def test_ab_data_contract_and_six_equal_arms(ab_users: pd.DataFrame) -> None:
    assert list(ab_users.columns) == AB_COLUMNS
    assert len(ab_users) == 6 * N_PER_GROUP == 211_896
    assert ab_users["user_id"].is_unique
    counts = ab_users.groupby("group_id").size().to_dict()
    assert counts == {group_id: N_PER_GROUP for group_id in range(6)}
    assert ab_users.loc[ab_users["is_converted"] == 0, "payment_amount"].eq(0).all()
    assert ab_users.loc[ab_users["is_converted"] == 1, "payment_amount"].gt(0).all()
    assert not ab_users[AB_COLUMNS].isna().any().any()


def test_ab_analysis_srm_and_holm_families(ab_users: pd.DataFrame) -> None:
    result = analyze_ab(ab_users, alpha=0.05, alternative="greater")
    assert result["srm"]["df"] == 5
    assert result["srm"]["p_value"] == pytest.approx(1.0)
    assert result["srm"]["status"] == "pass"
    assert result["cvr"]["family_size"] == 5
    assert result["total_gmv"]["family_size"] == 5
    for row in result["cvr"]["comparisons"]:
        assert row["p_holm"] >= row["p_raw"]
        assert 0.0 <= row["p_raw"] <= 1.0
        assert row["difference_ci95_newcombe_wilson"][0] < row["absolute_lift"]
        assert row["absolute_lift"] < row["difference_ci95_newcombe_wilson"][1]
    for row in result["total_gmv"]["comparisons"]:
        assert row["p_holm"] >= row["p_raw"]
        assert row["df"] > 1000
        assert row["difference_ci95_welch"][0] < row["total_gmv_lift"]
        assert row["total_gmv_lift"] < row["difference_ci95_welch"][1]


def test_funnel_event_schema_and_payment_rule(funnel_events: pd.DataFrame) -> None:
    assert list(funnel_events.columns) == FUNNEL_COLUMNS
    assert funnel_events["user_id"].nunique() == 60_000
    assert set(funnel_events["behavior_type"]) == set(FUNNEL_STAGES) | {RETENTION_EVENT}
    non_pay = funnel_events["behavior_type"] != "pay_success"
    assert funnel_events.loc[non_pay, "payment_amount"].isna().all()
    pay = funnel_events.loc[funnel_events["behavior_type"] == "pay_success", "payment_amount"]
    assert pay.notna().all() and (pay > 0).all()
    lottery = funnel_events["behavior_type"] == "lottery_open"
    assert funnel_events.loc[~lottery, "reward_type"].isna().all()
    assert funnel_events.loc[lottery, "reward_type"].notna().all()
    assert set(funnel_events.loc[lottery, "reward_type"]) == set(REWARD_TYPES)

    impressions_per_user = (
        funnel_events.loc[funnel_events["behavior_type"].eq("impression")]
        .groupby("user_id")
        .size()
    )
    egg_clicks_per_user = (
        funnel_events.loc[funnel_events["behavior_type"].eq("egg_click")]
        .groupby("user_id")
        .size()
    )
    assert impressions_per_user.max() > 1
    assert egg_clicks_per_user.max() > 1
    assert (impressions_per_user > 1).any()
    assert (egg_clicks_per_user > 1).any()

    revisits = funnel_events.loc[funnel_events["behavior_type"].eq(RETENTION_EVENT)]
    assert len(revisits) > 0
    assert revisits["payment_amount"].isna().all()
    assert revisits["reward_type"].isna().all()
    enter_time = (
        funnel_events.loc[funnel_events["behavior_type"].eq("activity_enter")]
        .groupby("user_id")["timestamp"]
        .min()
    )
    mapped_enter = revisits["user_id"].map(enter_time)
    assert mapped_enter.notna().all()
    assert (revisits["timestamp"].dt.normalize() - mapped_enter.dt.normalize()).dt.days.eq(7).all()


def test_funnel_generated_counts(funnel_events: pd.DataFrame) -> None:
    result = analyze_funnel(funnel_events)
    counts = result["overall"]["stage_counts"]
    assert counts[0] == 39_883
    assert counts == sorted(counts, reverse=True)
    assert counts == [39_883, 32_295, 21_011, 16_731, 4_508, 3_726]
    assert counts[-1] == result["overall"]["matched_payers"] == 3_726
    transitions = result["overall"]["transitions"]
    assert sum(t["dropoff_users"] for t in transitions) == counts[0] - counts[-1]
    assert (
        result["overall"]["weakest_conditional_transition"]["to_stage"]
        == "order_place"
    )
    assert (
        result["overall"]["largest_absolute_dropoff_transition"]["to_stage"]
        == "order_place"
    )
    assert result["overall"]["matched_gmv"] > 0
    assert len(result["channels"]) == 5


def test_funnel_strictly_later_matching() -> None:
    """Out-of-order lottery_open must not be matched after a later egg_click."""
    base = pd.Timestamp("2026-11-10 10:00:00")
    rows = []

    # User A completes all six stages in strict order.
    for offset, stage in enumerate(FUNNEL_STAGES, start=0):
        rows.append(
            (
                "A",
                base + pd.Timedelta(minutes=offset),
                stage,
                "test-channel",
                100.0 if stage == "pay_success" else np.nan,
                "积分" if stage == "lottery_open" else np.nan,
            )
        )

    # User B has lottery_open before egg_click, so matching stops at egg_click.
    rows.extend(
        [
            ("B", base, "impression", "test-channel", np.nan, np.nan),
            ("B", base + pd.Timedelta(minutes=1), "activity_enter", "test-channel", np.nan, np.nan),
            ("B", base + pd.Timedelta(minutes=3), "egg_click", "test-channel", np.nan, np.nan),
            ("B", base + pd.Timedelta(minutes=2), "lottery_open", "test-channel", np.nan, "满减券"),
            ("B", base + pd.Timedelta(minutes=4), "order_place", "test-channel", np.nan, np.nan),
            ("B", base + pd.Timedelta(minutes=5), "pay_success", "test-channel", 50.0, np.nan),
        ]
    )
    events = pd.DataFrame(rows, columns=FUNNEL_COLUMNS)
    result = analyze_funnel(
        events,
        observation_end="2026-11-30 00:00:00",
        window_days=7,
    )
    assert result["overall"]["stage_counts"] == [2, 2, 2, 1, 1, 1]
    assert result["overall"]["matched_gmv"] == pytest.approx(100.0)
