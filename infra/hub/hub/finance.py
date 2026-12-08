"""Finance worker: budget-hygiene KPIs mirrored from Actual (design §2.4).

`compute_kpis` is pure (data in, dict out) so it can be tested without Actual;
`refresh` does the fetching.
"""

import json
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from .actual import ActualClient

log = logging.getLogger("hub.finance")

DEFAULT_CADENCE_DAYS = 31


@dataclass(frozen=True)
class ReconcilePlan:
    """How often each account is expected to be reconciled, in days.

    File format (JSON; see reconcile-plan.example.json):
        {"default_days": 31, "accounts": {"Ally Savings": 90, "Cash - Vault": null}}
    An account not listed gets default_days; null means "don't track this account".
    """
    default_days: int | None = DEFAULT_CADENCE_DAYS
    accounts: dict[str, int | None] = field(default_factory=dict)

    def cadence(self, account_name: str) -> int | None:
        return self.accounts.get(account_name, self.default_days)

    def warn_unknown(self, account_names: Iterable[str]) -> None:
        unknown = set(self.accounts) - set(account_names)
        if unknown:
            log.warning("reconcile plan lists unknown accounts (typo?): %s", sorted(unknown))

    @classmethod
    def load(cls, path: str) -> "ReconcilePlan":
        # A missing file is fine (everything on the default); a malformed one raises,
        # failing the worker run so the error shows in /api/health instead of being guessed around.
        if not path or not os.path.exists(path):
            return cls()
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        return cls.parse(raw)

    @classmethod
    def parse(cls, raw: dict) -> "ReconcilePlan":
        def days(value, where):
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"reconcile plan: {where} must be a positive whole number "
                                 f"of days or null, got {value!r}")
            return value
        default = days(raw.get("default_days", DEFAULT_CADENCE_DAYS), "default_days")
        accounts = {name: days(v, f"accounts[{name!r}]")
                    for name, v in (raw.get("accounts") or {}).items()}
        return cls(default, accounts)


def _leaves(txn: dict) -> list[dict]:
    """A split parent carries no category itself; its children do."""
    if txn.get("is_parent"):
        return txn.get("subtransactions") or []
    return [txn]


def compute_kpis(accounts: list[dict], txns_by_account: dict[str, list[dict]],
                 budget_month: dict, today: date, plan: ReconcilePlan) -> dict:
    month = today.strftime("%Y-%m")
    offbudget = {a["id"]: a["offbudget"] for a in accounts}

    # transfer_id points at the counterpart transaction; we need its account to know
    # whether the transfer crosses the on/off-budget line.
    account_of_txn = {t["id"]: acct_id for acct_id, txns in txns_by_account.items() for t in txns}

    # Uncategorized — mirrors Actual's own "uncategorized" view: on-budget accounts,
    # no category, excluding transfers between two on-budget accounts (those need none).
    uncategorized = 0
    for acct_id, txns in txns_by_account.items():
        if offbudget[acct_id]:
            continue
        for t in txns:
            for leaf in _leaves(t):
                if leaf.get("category") or leaf.get("starting_balance_flag"):
                    continue
                other = account_of_txn.get(leaf.get("transfer_id"))
                if other is not None and not offbudget.get(other, True):
                    continue
                uncategorized += 1

    # Reconciliation — open, on-budget accounts only (off-budget trackers such as
    # investments are rarely reconciled and would just be noise). The API doesn't
    # expose Actual's last_reconciled timestamp, so we use the newest reconciled
    # transaction's date as the proxy. Each account is judged against its own cadence
    # from the reconcile plan rather than one global threshold.
    unreconciled = 0
    reconciliation = []
    for a in accounts:
        if a["closed"] or a["offbudget"]:
            continue
        txns = txns_by_account[a["id"]]
        pending = sum(1 for t in txns if not t.get("reconciled"))
        unreconciled += pending
        reconciled_dates = [t["date"] for t in txns if t.get("reconciled")]
        last = max(reconciled_dates) if reconciled_dates else None
        days_since = (today - date.fromisoformat(last)).days if last else None
        cadence = plan.cadence(a["name"])
        # Nothing waiting means nothing to reconcile, however long ago the last one was.
        overdue = (cadence is not None and pending > 0
                   and (days_since is None or days_since > cadence))
        reconciliation.append({
            "account": a["name"],
            "unreconciled": pending,
            "last_reconciled": last,
            "days_since": days_since,
            "cadence_days": cadence,
            "overdue": overdue,
        })

    def urgency(r):
        # Most overdue first (never-reconciled ahead of any date), then soonest due,
        # then untracked accounts.
        if r["cadence_days"] is None:
            return (2, 0)
        if r["days_since"] is None:
            return (0, float("-inf")) if r["overdue"] else (1, float("inf"))
        return (0 if r["overdue"] else 1, r["cadence_days"] - r["days_since"])
    reconciliation.sort(key=urgency)
    overdue_accounts = [r for r in reconciliation if r["overdue"]]

    # Overspent — visible expense categories with a negative balance this month.
    overspent = sorted(
        c["name"]
        for g in budget_month["categoryGroups"]
        if not g.get("is_income")
        for c in g["categories"]
        if not c.get("hidden") and (c.get("balance") or 0) < 0
    )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "month": month,
        "uncategorized_transactions": uncategorized,
        "overspent_categories": len(overspent),
        "overspent_category_names": overspent,
        "unreconciled_transactions": unreconciled,
        "overdue_accounts": len(overdue_accounts),
        "most_overdue": overdue_accounts[0] if overdue_accounts else None,
        "accounts": reconciliation,
    }


def refresh(client: ActualClient, plan_path: str, today: date | None = None) -> dict:
    today = today or date.today()
    # Re-read every run so plan edits apply without restarting the Hub.
    plan = ReconcilePlan.load(plan_path)
    accounts = client.accounts()
    plan.warn_unknown(a["name"] for a in accounts)
    txns_by_account = {a["id"]: client.transactions(a["id"]) for a in accounts}
    return compute_kpis(accounts, txns_by_account, client.budget_month(today.strftime("%Y-%m")),
                        today, plan)
