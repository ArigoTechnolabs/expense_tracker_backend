from django.db.models import Sum
from collections import defaultdict


def get_owner_display_name(user):
    """
    Returns the display name for the group owner.
    e.g. "John Doe (Owner)" or "john@example.com (Owner)" if no name set.
    """
    full_name = " ".join(filter(None, [user.first_name, user.last_name]))
    return (full_name if full_name.strip() else user.email) + " (Owner)"


def calculate_group_summary(group, transactions, request_user):
    """
    Calculate group totals, member breakdown, and remaining settlements.

    Settlement suggestion approach:
    ─────────────────────────────────────────────────────────────────
    Phase A — Expense pass:
        Build a raw debt_map {debtor_id: {creditor_id: amount}} purely
        from expense splits (who owes whom, before any settlement).

    Phase B — Settlement pass:
        Walk through every recorded income (settlement) transaction and
        reduce the exact (from → to) pair in debt_map by that amount.
        Remaining amounts in debt_map = what still needs to be paid.

    This means settling A→B can NEVER affect what C owes D.
    ─────────────────────────────────────────────────────────────────
    """
    from apps.group.models import Person

    # Pre-fetch split_between to avoid N+1
    transactions = transactions.prefetch_related("split_between")

    # ── Basic totals (display only) ───────────────────────────────────────────
    total_expenses_val = transactions.filter(type="expense").aggregate(
        total=Sum("amount")
    )["total"]
    total_expenses = (
        float(total_expenses_val) if total_expenses_val is not None else 0.0
    )

    total_income_val = transactions.filter(type="income").aggregate(
        total=Sum("amount")
    )["total"]
    total_income = float(total_income_val) if total_income_val is not None else 0.0

    # ── Member setup ──────────────────────────────────────────────────────────
    people = Person.objects.filter(group=group)

    full_owner_name = get_owner_display_name(request_user)

    # member_stats keyed by person_id (None = owner)
    member_stats = {}
    member_stats[None] = {
        "id": None,
        "name": full_owner_name,
        "spent": 0.0,
        "paid_settle": 0.0,
        "received_settle": 0.0,
        "must_pay_total": 0.0,
    }
    for p in people:
        member_stats[p.id] = {
            "id": p.id,
            "name": p.name,
            "spent": 0.0,
            "paid_settle": 0.0,
            "received_settle": 0.0,
            "must_pay_total": 0.0,
        }

    # ── Phase A: Process expense transactions ─────────────────────────────────
    #
    # For each expense we build TWO things simultaneously:
    #   1. member_stats  — for the member_summary display (spent, fair_share, net_balance)
    #   2. raw_debt_map  — {debtor_id: {creditor_id: float}}
    #                      "debtor owes creditor this much, purely from expenses"
    #
    # raw_debt_map is built per-transaction so the routing is locked:
    # whoever paid the bill is the creditor for that bill's debtors.

    # raw_debt_map[debtor_id][creditor_id] = amount owed
    raw_debt_map = defaultdict(lambda: defaultdict(float))

    expense_transactions = [t for t in transactions if t.type == "expense"]
    income_transactions = [t for t in transactions if t.type == "income"]

    for t in expense_transactions:
        amount = float(t.amount)
        payer_id = t.person_id  # None = owner

        if payer_id in member_stats:
            member_stats[payer_id]["spent"] += amount

        # Determine who is splitting this expense
        involved_ids = [p.id for p in t.split_between.all()]
        if not involved_ids:
            # Empty split_between → split with everyone in the group
            participants = list(member_stats.keys())
        else:
            participants = involved_ids.copy()
            if t.include_owner:
                participants.append(None)

        share = amount / len(participants) if participants else 0.0

        for p_id in participants:
            if p_id not in member_stats:
                continue
            member_stats[p_id]["must_pay_total"] += share

            # In raw_debt_map: participant owes payer their share,
            # UNLESS the participant IS the payer (they already paid).
            if p_id != payer_id:
                raw_debt_map[p_id][payer_id] += share

    # ── Phase B: Apply recorded settlements to raw_debt_map ───────────────────
    #
    # Each income transaction = "from_person paid to_person amount".
    # We reduce raw_debt_map[from_id][to_id] by that amount.
    #
    # If they paid more than they owed on that direct pair, the excess
    # reduces the other direction (to_id owes from_id less, or creates
    # a reverse credit). We also update member_stats for display.

    for t in income_transactions:
        amount = float(t.amount)
        from_id = t.person_id  # payer of settlement (None = owner)
        to_id = t.to_person_id  # receiver of settlement (None = owner)

        if from_id in member_stats:
            member_stats[from_id]["paid_settle"] += amount
        if to_id in member_stats:
            member_stats[to_id]["received_settle"] += amount

        # Reduce the locked debt pair
        direct_debt = raw_debt_map[from_id][to_id]  # 0.0 if no entry (defaultdict)
        reverse_debt = raw_debt_map[to_id][from_id]  # 0.0 if no entry

        if direct_debt > 0.001:
            if amount <= direct_debt + 0.001:
                # Normal case: partial or exact payment on the direct pair
                raw_debt_map[from_id][to_id] = max(0.0, direct_debt - amount)
            else:
                # Overpaid on direct pair — clear it, then net against reverse
                raw_debt_map[from_id][to_id] = 0.0
                overpaid = amount - direct_debt
                if reverse_debt >= overpaid - 0.001:
                    # Reverse debt absorbs the overpayment
                    raw_debt_map[to_id][from_id] = max(0.0, reverse_debt - overpaid)
                else:
                    # Overpayment exceeds reverse debt too — to_id now owes from_id
                    raw_debt_map[to_id][from_id] = 0.0
                    net_owed = overpaid - reverse_debt
                    raw_debt_map[to_id][from_id] = round(net_owed, 2)
        elif reverse_debt > 0.001:
            # No direct debt but reverse exists — reduce it (from_id is paying back)
            raw_debt_map[to_id][from_id] = max(0.0, reverse_debt - amount)
            if amount > reverse_debt + 0.001:
                # Overpaid beyond reverse too
                extra = amount - reverse_debt
                raw_debt_map[from_id][to_id] = round(extra, 2)
        else:
            # No prior debt in either direction — this is a fresh settlement
            # (e.g., someone voluntarily paying ahead). Record it as a credit
            # meaning to_id now owes from_id.
            raw_debt_map[to_id][from_id] = round(amount, 2)

    # ── Build member_summary ──────────────────────────────────────────────────
    member_summary = []
    for m_id, stats in member_stats.items():
        contribution = stats["spent"] + stats["paid_settle"] - stats["received_settle"]
        net_balance = contribution - stats["must_pay_total"]

        member_summary.append(
            {
                "id": stats["id"],
                "name": stats["name"],
                "total_income": round(stats["received_settle"], 2),
                "total_expense": round(stats["spent"], 2),
                "paid_settlement": round(stats["paid_settle"], 2),
                "fair_share": round(stats["must_pay_total"], 2),
                "net_balance": round(net_balance, 2),
                "balance": round(contribution, 2),  # backward compat
            }
        )

    # ── Build remaining settlements from raw_debt_map ─────────────────────────
    #
    # At this point raw_debt_map only contains what is STILL owed after
    # recorded settlements. We just flatten it into the response list.
    # No re-routing: A→B entry only changes when A actually pays B.

    id_to_name = {stats["id"]: stats["name"] for stats in member_stats.values()}

    settlements = []
    for debtor_id, creditor_map in raw_debt_map.items():
        for creditor_id, remaining in creditor_map.items():
            if remaining > 0.01:
                settlements.append(
                    {
                        "from": id_to_name.get(debtor_id, str(debtor_id)),
                        "to": id_to_name.get(creditor_id, str(creditor_id)),
                        "amount": round(remaining, 2),
                    }
                )

    # Sort for consistent output: largest amount first
    settlements.sort(key=lambda x: x["amount"], reverse=True)

    return {
        "summary": {
            "total_income": total_income,
            "total_expenses": total_expenses,
            "balance": total_expenses,
            "fair_share_per_person": round(
                total_expenses / len(member_stats) if member_stats else 0, 2
            ),
        },
        "member_summary": member_summary,
        "settlements": settlements,
    }
