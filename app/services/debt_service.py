from typing import Any, Dict, Optional

from app.services.investment_service import round_brl

VALID_INTEREST_PERIODS = {"monthly", "yearly"}
VALID_INTEREST_TYPES = {"compound", "simple"}


def get_monthly_decimal_rate(
    interest_rate: Optional[float],
    interest_period: Optional[str] = "monthly",
    interest_type: Optional[str] = "compound",
) -> float:
    """Converte a taxa percentual informada (% a.m. ou % a.a.) em taxa decimal mensal."""
    rate = float(interest_rate or 0.0)
    if rate <= 0:
        return 0.0

    period = (interest_period or "monthly").strip().lower()
    kind = (interest_type or "compound").strip().lower()

    if period == "yearly":
        if kind == "simple":
            return (rate / 100.0) / 12.0
        return ((1.0 + rate / 100.0) ** (1.0 / 12.0)) - 1.0

    return rate / 100.0


def calculate_debt_schedule(
    base_amount: float,
    installments: Optional[int] = None,
    has_interest: bool = False,
    interest_rate: Optional[float] = None,
    interest_period: Optional[str] = "monthly",
    interest_type: Optional[str] = "compound",
) -> Dict[str, Optional[float]]:
    """
    Calcula o valor da parcela e o valor total final de uma divida:
    - Sem juros: se installments > 1, calcula parcela = base_amount / installments.
    - Com juros: calcula parcela e total final via Tabela Price (compound) ou Juros Simples (simple),
      suportando taxa mensal (monthly) ou anual (yearly).
    """
    clean_base = round_brl(max(float(base_amount or 0.0), 0.0))
    n = int(installments) if installments is not None and int(installments) > 0 else None

    if not has_interest:
        monthly_payment = round_brl(clean_base / n) if (n is not None and n > 1) else None
        return {
            "principal_amount": None,
            "total_amount": clean_base,
            "monthly_payment": monthly_payment,
            "total_interest": 0.0,
            "monthly_rate_pct": 0.0,
        }

    period = (interest_period or "monthly").strip().lower()
    if period not in VALID_INTEREST_PERIODS:
        period = "monthly"

    kind = (interest_type or "compound").strip().lower()
    if kind not in VALID_INTEREST_TYPES:
        kind = "compound"

    i = get_monthly_decimal_rate(interest_rate, period, kind)

    if n is None:
        return {
            "principal_amount": clean_base,
            "total_amount": clean_base,
            "monthly_payment": None,
            "total_interest": 0.0,
            "monthly_rate_pct": round(i * 100.0, 4),
        }

    if i <= 0:
        monthly_payment = round_brl(clean_base / n) if n > 1 else clean_base
        total_amount = clean_base
    elif kind == "simple":
        exact_total = clean_base * (1.0 + i * n)
        monthly_payment = round_brl(exact_total / n)
        total_amount = round_brl(monthly_payment * n)
    else:
        # Juros compostos (Tabela Price)
        if n == 1:
            monthly_payment = round_brl(clean_base * (1.0 + i))
            total_amount = monthly_payment
        else:
            factor = (i * ((1.0 + i) ** n)) / (((1.0 + i) ** n) - 1.0)
            monthly_payment = round_brl(clean_base * factor)
            total_amount = round_brl(monthly_payment * n)

    total_interest = round_brl(max(total_amount - clean_base, 0.0))
    return {
        "principal_amount": clean_base,
        "total_amount": total_amount,
        "monthly_payment": monthly_payment,
        "total_interest": total_interest,
        "monthly_rate_pct": round(i * 100.0, 4),
    }


def normalize_debt_create_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Normaliza dados de criacao de divida, aplicando calculo automatico de parcelas
    sem juros (quando installments > 1) ou com juros (respeitando ajustes manuais).
    """
    data = dict(payload)

    raw_has_interest = data.get("has_interest")
    if raw_has_interest is None:
        has_interest = bool(data.get("interest_rate") and float(data["interest_rate"]) > 0)
    else:
        has_interest = bool(raw_has_interest)

    installments = data.get("installments")
    if installments is not None and int(installments) <= 0:
        installments = None
        data["installments"] = None

    if not has_interest:
        data["has_interest"] = False
        data["interest_rate"] = None
        data["interest_period"] = None
        data["interest_type"] = None
        data["principal_amount"] = None

        total_amount = round_brl(float(data["total_amount"]))
        data["total_amount"] = total_amount

        if installments and int(installments) > 1 and data.get("monthly_payment") is None:
            data["monthly_payment"] = round_brl(total_amount / int(installments))
        return data

    # Com juros habilitado
    data["has_interest"] = True
    period = (data.get("interest_period") or "monthly").strip().lower()
    data["interest_period"] = period if period in VALID_INTEREST_PERIODS else "monthly"

    kind = (data.get("interest_type") or "compound").strip().lower()
    data["interest_type"] = kind if kind in VALID_INTEREST_TYPES else "compound"

    raw_total = round_brl(float(data["total_amount"]))
    raw_principal = data.get("principal_amount")
    principal = round_brl(float(raw_principal)) if (raw_principal is not None and float(raw_principal) > 0) else raw_total
    data["principal_amount"] = principal

    sched = calculate_debt_schedule(
        base_amount=principal,
        installments=installments,
        has_interest=True,
        interest_rate=data.get("interest_rate"),
        interest_period=data["interest_period"],
        interest_type=data["interest_type"],
    )

    if data.get("monthly_payment") is None and sched["monthly_payment"] is not None:
        data["monthly_payment"] = sched["monthly_payment"]
        if raw_total == principal and sched["total_amount"] is not None:
            data["total_amount"] = sched["total_amount"]
    else:
        data["total_amount"] = raw_total

    return data


def apply_debt_update(debt_obj: Any, updates: Dict[str, Any]) -> None:
    """
    Aplica atualizacao parcial ou completa em uma instancia Debt existente,
    garantindo limpeza dos campos de juros ao desmarcar a opcao e calculo automatico.
    """
    clean_updates = dict(updates)
    for non_null_col in ("name", "total_amount", "paid_amount", "active"):
        if non_null_col in clean_updates and clean_updates[non_null_col] is None:
            clean_updates.pop(non_null_col)

    for k, v in clean_updates.items():
        setattr(debt_obj, k, v)

    if debt_obj.installments is not None and int(debt_obj.installments) <= 0:
        debt_obj.installments = None

    effective_has_interest = (
        bool(debt_obj.has_interest)
        if debt_obj.has_interest is not None
        else bool(debt_obj.interest_rate and debt_obj.interest_rate > 0)
    )

    if not effective_has_interest:
        debt_obj.has_interest = False
        debt_obj.interest_rate = None
        debt_obj.interest_period = None
        debt_obj.interest_type = None
        debt_obj.principal_amount = None

        if (
            debt_obj.installments
            and int(debt_obj.installments) > 1
            and (
                debt_obj.monthly_payment is None
                or (
                    "monthly_payment" not in clean_updates
                    and ("total_amount" in clean_updates or "installments" in clean_updates or "has_interest" in clean_updates)
                )
            )
        ):
            debt_obj.monthly_payment = round_brl(float(debt_obj.total_amount) / int(debt_obj.installments))
        return

    # Com juros habilitado
    debt_obj.has_interest = True
    period = (debt_obj.interest_period or "monthly").strip().lower()
    debt_obj.interest_period = period if period in VALID_INTEREST_PERIODS else "monthly"

    kind = (debt_obj.interest_type or "compound").strip().lower()
    debt_obj.interest_type = kind if kind in VALID_INTEREST_TYPES else "compound"

    if debt_obj.principal_amount is None or float(debt_obj.principal_amount) <= 0:
        debt_obj.principal_amount = round_brl(float(debt_obj.total_amount))

    if debt_obj.monthly_payment is None and debt_obj.installments and int(debt_obj.installments) >= 1:
        sched = calculate_debt_schedule(
            base_amount=float(debt_obj.principal_amount),
            installments=int(debt_obj.installments),
            has_interest=True,
            interest_rate=debt_obj.interest_rate,
            interest_period=debt_obj.interest_period,
            interest_type=debt_obj.interest_type,
        )
        debt_obj.monthly_payment = sched["monthly_payment"]
        if "total_amount" not in clean_updates and sched["total_amount"] is not None:
            debt_obj.total_amount = sched["total_amount"]


def serialize_debt(debt_obj: Any) -> Dict[str, Any]:
    """Serializa instancia ORM Debt incluindo progress_pct e normalizando has_interest legado."""
    pct = (debt_obj.paid_amount / debt_obj.total_amount * 100) if debt_obj.total_amount > 0 else 0.0
    row = {c.name: getattr(debt_obj, c.name) for c in debt_obj.__table__.columns}
    if row.get("has_interest") is None:
        row["has_interest"] = bool(row.get("interest_rate") and float(row["interest_rate"]) > 0)
    row["progress_pct"] = round(pct, 1)
    return row
