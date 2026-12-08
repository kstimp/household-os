import json
from datetime import date

import pytest

from hub.finance import DEFAULT_CADENCE_DAYS, ReconcilePlan, compute_kpis

TODAY = date(2026, 10, 15)

ACCOUNTS = [
    {"id": "chk", "name": "Checking", "offbudget": False, "closed": False},
    {"id": "cc", "name": "Visa", "offbudget": False, "closed": False},
    {"id": "inv", "name": "401k", "offbudget": True, "closed": False},
    {"id": "old", "name": "Old savings", "offbudget": False, "closed": True},
]
TXNS = {
    "chk": [
        {"id": "t1", "date": "2026-09-01", "category": "food", "reconciled": True},
        {"id": "t2", "date": "2026-10-10", "category": None},                     # uncategorized
        {"id": "t3", "date": "2026-10-11", "category": None, "transfer_id": "t5"},  # on->on transfer
        {"id": "t4", "date": "2026-10-12", "category": None, "transfer_id": "t6"},  # on->off: needs one
        {"id": "t7", "date": "2026-10-12", "is_parent": True, "category": None,
         "subtransactions": [{"id": "t7a", "category": "food"}, {"id": "t7b", "category": None}]},
        {"id": "t8", "date": "2026-01-01", "category": None, "starting_balance_flag": True,
         "reconciled": True},
    ],
    "cc": [{"id": "t5", "date": "2026-10-11", "category": None, "transfer_id": "t3"}],
    "inv": [{"id": "t6", "date": "2026-10-12", "category": None, "transfer_id": "t4"}],
    "old": [{"id": "t9", "date": "2020-01-01", "category": None}],               # closed, still counts
}
MONTH = {"categoryGroups": [
    {"is_income": False, "categories": [
        {"name": "Food", "balance": -500},
        {"name": "Gas", "balance": 100},
        {"name": "Hidden", "hidden": True, "balance": -5},
    ]},
    {"is_income": True, "categories": [{"name": "Salary", "balance": -1}]},
]}


def kpis(plan=None):
    return compute_kpis(ACCOUNTS, TXNS, MONTH, TODAY, plan or ReconcilePlan())


def test_uncategorized_matches_actual_view():
    # t2, t4 (transfer to off-budget), t7b (split child), t9 (closed on-budget account)
    assert kpis()["uncategorized_transactions"] == 4


def test_overspent_ignores_hidden_and_income():
    k = kpis()
    assert k["overspent_categories"] == 1
    assert k["overspent_category_names"] == ["Food"]


def test_unreconciled_counts_open_on_budget_top_level_only():
    # chk: t2, t3, t4, t7 ; cc: t5 — not inv (off-budget) or old (closed)
    assert kpis()["unreconciled_transactions"] == 5


def test_per_account_unreconciled_breakdown_sums_to_total():
    k = kpis()
    by_name = {a["account"]: a["unreconciled"] for a in k["accounts"]}
    assert by_name == {"Checking": 4, "Visa": 1}
    assert sum(by_name.values()) == k["unreconciled_transactions"]


def test_default_plan_flags_stale_and_never_reconciled():
    # Checking: last reconciled 2026-09-01, 44 days ago > 31. Visa: never, with pending txns.
    k = kpis()
    assert k["overdue_accounts"] == 2
    assert k["most_overdue"]["account"] == "Visa"  # never-reconciled sorts first
    chk = next(a for a in k["accounts"] if a["account"] == "Checking")
    assert chk == {"account": "Checking", "unreconciled": 4, "last_reconciled": "2026-09-01",
                   "days_since": 44, "cadence_days": DEFAULT_CADENCE_DAYS, "overdue": True}


def test_plan_cadence_and_untracked_accounts():
    plan = ReconcilePlan(default_days=31, accounts={"Checking": 60, "Visa": None})
    k = kpis(plan)
    assert k["overdue_accounts"] == 0
    assert k["most_overdue"] is None
    # Tracked-but-not-due first, untracked last.
    assert [a["account"] for a in k["accounts"]] == ["Checking", "Visa"]
    assert k["accounts"][1]["cadence_days"] is None


def test_no_pending_transactions_is_never_overdue():
    accounts = [{"id": "s", "name": "Savings", "offbudget": False, "closed": False}]
    txns = {"s": [{"id": "x", "date": "2025-01-01", "category": "c", "reconciled": True}]}
    k = compute_kpis(accounts, txns, MONTH, TODAY, ReconcilePlan())
    assert k["accounts"][0]["days_since"] > 31
    assert k["overdue_accounts"] == 0


def test_plan_load_missing_file_uses_default(tmp_path):
    assert ReconcilePlan.load(str(tmp_path / "nope.json")) == ReconcilePlan()


def test_plan_load_file(tmp_path):
    f = tmp_path / "plan.json"
    f.write_text(json.dumps({"default_days": 14, "accounts": {"A": 90, "B": None}}))
    plan = ReconcilePlan.load(str(f))
    assert (plan.cadence("A"), plan.cadence("B"), plan.cadence("C")) == (90, None, 14)


@pytest.mark.parametrize("bad", [0, -5, "30", 1.5, True])
def test_plan_rejects_bad_days(bad):
    with pytest.raises(ValueError):
        ReconcilePlan.parse({"accounts": {"A": bad}})


def test_no_open_accounts():
    k = compute_kpis([], {}, {"categoryGroups": []}, TODAY, ReconcilePlan())
    assert k["most_overdue"] is None
    assert k["overdue_accounts"] == 0
    assert k["uncategorized_transactions"] == 0


def test_example_plan_parses():
    from pathlib import Path
    example = Path(__file__).parent.parent / "reconcile-plan.example.json"
    assert ReconcilePlan.load(str(example)).cadence("Cash - Vault") is None
