from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import (
    Invoice,
    InvoicePayment,
    InvoiceStatus,
    Project,
    ProjectCost,
    Timesheet,
)

TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")
ZERO = Decimal("0.00")


def _quantize_money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _calc_margin_rate(gross_profit: Decimal, revenue_base: Decimal) -> Optional[Decimal]:
    """計算毛利率（以小數表示，例如 0.3250 代表 32.50%）；分母為 0 時回傳 None。"""
    if revenue_base <= ZERO:
        return None
    return (gross_profit / revenue_base).quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


@dataclass
class ProjectProfitability:
    project_id: int
    project_code: str
    project_name: str

    contract_amount: Decimal
    budget_cost: Decimal
    total_hours: Decimal
    labor_cost: Decimal
    direct_cost: Decimal
    total_cost: Decimal

    invoiced_amount: Decimal
    collected_amount: Decimal

    contract_gross_profit: Decimal
    contract_gross_margin: Optional[Decimal]

    invoiced_gross_profit: Decimal
    invoiced_gross_margin: Optional[Decimal]

    collected_gross_profit: Decimal
    collected_gross_margin: Optional[Decimal]

    budget_remaining: Decimal
    budget_utilization: Optional[Decimal]

    @property
    def is_over_budget(self) -> bool:
        return self.total_cost > self.budget_cost


def calculate_project_profitability(db: Session, project_id: int) -> ProjectProfitability:
    project = db.scalar(select(Project).where(Project.id == project_id))
    if project is None:
        raise ValueError(f"Project id={project_id} not found")

    timesheets = db.scalars(select(Timesheet).where(Timesheet.project_id == project_id)).all()
    total_hours = ZERO
    labor_cost = ZERO
    for ts in timesheets:
        hours = Decimal(ts.hours)
        rate = Decimal(ts.hourly_rate_snapshot)
        total_hours += hours
        labor_cost += hours * rate

    total_hours = total_hours.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    labor_cost = _quantize_money(labor_cost)

    costs = db.scalars(select(ProjectCost).where(ProjectCost.project_id == project_id)).all()
    direct_cost = sum((Decimal(c.amount) for c in costs), ZERO)
    direct_cost = _quantize_money(direct_cost)

    total_cost = _quantize_money(labor_cost + direct_cost)

    invoices = db.scalars(
        select(Invoice).where(
            Invoice.project_id == project_id,
            Invoice.status.notin_([InvoiceStatus.DRAFT, InvoiceStatus.CANCELLED]),
        )
    ).all()
    invoiced_amount = _quantize_money(sum((Decimal(inv.amount) for inv in invoices), ZERO))

    invoice_ids = [inv.id for inv in invoices]
    collected_amount = ZERO
    if invoice_ids:
        payments = db.scalars(
            select(InvoicePayment).where(InvoicePayment.invoice_id.in_(invoice_ids))
        ).all()
        collected_amount = _quantize_money(sum((Decimal(p.amount) for p in payments), ZERO))

    contract_amount = _quantize_money(Decimal(project.contract_amount))
    budget_cost = _quantize_money(Decimal(project.budget_cost))

    contract_gross_profit = _quantize_money(contract_amount - total_cost)
    contract_gross_margin = _calc_margin_rate(contract_gross_profit, contract_amount)

    invoiced_gross_profit = _quantize_money(invoiced_amount - total_cost)
    invoiced_gross_margin = _calc_margin_rate(invoiced_gross_profit, invoiced_amount)

    collected_gross_profit = _quantize_money(collected_amount - total_cost)
    collected_gross_margin = _calc_margin_rate(collected_gross_profit, collected_amount)

    budget_remaining = _quantize_money(budget_cost - total_cost)
    budget_utilization = _calc_margin_rate(total_cost, budget_cost)

    return ProjectProfitability(
        project_id=project.id,
        project_code=project.project_code,
        project_name=project.name,
        contract_amount=contract_amount,
        budget_cost=budget_cost,
        total_hours=total_hours,
        labor_cost=labor_cost,
        direct_cost=direct_cost,
        total_cost=total_cost,
        invoiced_amount=invoiced_amount,
        collected_amount=collected_amount,
        contract_gross_profit=contract_gross_profit,
        contract_gross_margin=contract_gross_margin,
        invoiced_gross_profit=invoiced_gross_profit,
        invoiced_gross_margin=invoiced_gross_margin,
        collected_gross_profit=collected_gross_profit,
        collected_gross_margin=collected_gross_margin,
        budget_remaining=budget_remaining,
        budget_utilization=budget_utilization,
    )