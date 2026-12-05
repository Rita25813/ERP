import csv
import hashlib
import io
import re
import secrets
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from database import get_db, init_db
from models import (
    AuditLog,
    ChangeOrder,
    Client,
    Invoice,
    InvoicePayment,
    InvoiceStatus,
    Project,
    ProjectCost,
    ProjectStatus,
    Quotation,
    QuotationStatus,
    Timesheet,
    User,
    UserRole,
)
from profitability import calculate_project_profitability

app = FastAPI(title="Service Project ERP Enterprise")

# 允許從 GitHub Pages 或其他前端網域連線至本機/雲端後端 API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = Path(__file__).resolve().parent

ACTIVE_SESSIONS: dict[str, int] = {}


@app.on_event("startup")
def on_startup() -> None:
    init_db()


def hash_pw(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def write_audit(db: Session, user: User, action: str, target: str, detail: str = "") -> None:
    db.add(
        AuditLog(
            user_name=user.name,
            user_role=user.role.value,
            action=action,
            target=target,
            detail=detail,
        )
    )


def get_current_user(
    authorization: Optional[str] = Header(default=None),
    token: Optional[str] = None,
    db: Session = Depends(get_db),
) -> User:
    raw_token = None
    if authorization and authorization.startswith("Bearer "):
        raw_token = authorization.removeprefix("Bearer ").strip()
    elif token:
        raw_token = token.strip()

    if not raw_token or raw_token not in ACTIVE_SESSIONS:
        raise HTTPException(status_code=401, detail="請先登入系統")

    user = db.scalar(select(User).where(User.id == ACTIVE_SESSIONS[raw_token], User.is_active.is_(True)))
    if not user:
        raise HTTPException(status_code=401, detail="登入已失效，請重新登入")
    return user


def require_roles(*allowed_roles: UserRole):
    def _checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed_roles:
            raise HTTPException(status_code=403, detail=f"權限不足（目前角色：{user.role.value}）")
        return user

    return _checker


def require_write_roles(*allowed_roles: UserRole):
    def _checker(user: User = Depends(get_current_user)) -> User:
        if user.role == UserRole.AUDITOR:
            raise HTTPException(status_code=403, detail="稽核角色為唯讀權限，無法進行變更操作")
        if user.role not in allowed_roles:
            raise HTTPException(status_code=403, detail=f"權限不足（目前角色：{user.role.value}）")
        return user

    return _checker


class LoginRequest(BaseModel):
    email: str
    password: str


class QuotationCreate(BaseModel):
    quote_number: str = Field(..., min_length=1, max_length=50)
    client_name: str = Field(..., min_length=1, max_length=150)
    client_tax_id: Optional[str] = Field(default=None, max_length=20)
    contact_name: Optional[str] = Field(default=None, max_length=100)
    title: str = Field(..., min_length=1, max_length=200)
    status: QuotationStatus = QuotationStatus.SENT
    subtotal: Decimal = Field(..., gt=0)
    estimated_cost: Decimal = Field(default=Decimal("0.00"), ge=0)
    notes: Optional[str] = None


class QuotationStatusUpdate(BaseModel):
    status: QuotationStatus


class ConvertQuotationRequest(BaseModel):
    quotation_id: int
    project_code: str = Field(..., min_length=1, max_length=50)
    project_name: str = Field(..., min_length=1, max_length=200)


class ChangeOrderCreate(BaseModel):
    co_number: str = Field(..., min_length=1, max_length=50)
    title: str = Field(..., min_length=1, max_length=200)
    amount_delta: Decimal
    cost_delta: Decimal = Decimal("0.00")
    approved_date: date
    note: Optional[str] = None


class TimesheetCreate(BaseModel):
    user_name: Optional[str] = None
    hourly_rate: Optional[Decimal] = Field(default=None, ge=0)
    work_date: date
    hours: Decimal = Field(..., gt=0)
    note: Optional[str] = None


class CostCreate(BaseModel):
    category: str = Field(..., min_length=1, max_length=80)
    title: str = Field(..., min_length=1, max_length=200)
    amount: Decimal = Field(..., gt=0)
    tax_amount: Decimal = Field(default=Decimal("0.00"), ge=0)
    incurred_date: date
    vendor_name: Optional[str] = None
    receipt_no: Optional[str] = None
    note: Optional[str] = None


class InvoiceCreate(BaseModel):
    invoice_number: str = Field(..., min_length=1, max_length=50)
    gui_number: Optional[str] = None
    milestone_label: Optional[str] = None
    amount: Decimal = Field(..., gt=0)
    include_tax: bool = True
    issue_date: date
    due_date: date


class VoidInvoiceRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=255)


class PaymentCreate(BaseModel):
    paid_date: date
    amount: Decimal = Field(..., gt=0)
    bank_fee: Decimal = Field(default=Decimal("0.00"), ge=0)
    payment_method: Optional[str] = "匯款"
    note: Optional[str] = None


@app.get("/")
def index():
    return FileResponse(BASE_DIR / "project_dashboard.html")


@app.post("/api/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == payload.email.strip(), User.is_active.is_(True)))
    if not user or user.password_hash != hash_pw(payload.password):
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤")

    token = secrets.token_urlsafe(24)
    ACTIVE_SESSIONS[token] = user.id
    write_audit(db, user, "使用者登入", user.email)
    db.commit()
    return {
        "token": token,
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role.value,
        },
    }


@app.get("/api/me")
def get_me(user: User = Depends(get_current_user)):
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role.value,
    }


@app.get("/api/quotations")
def list_quotations(
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM, UserRole.SALES, UserRole.AUDITOR)),
    db: Session = Depends(get_db),
):
    quotes = db.scalars(select(Quotation).order_by(Quotation.id.desc())).all()
    result = []
    for q in quotes:
        client = db.scalar(select(Client).where(Client.id == q.client_id))
        result.append(
            {
                "id": q.id,
                "quote_number": q.quote_number,
                "client_name": client.name if client else "-",
                "client_tax_id": client.tax_id if client else "-",
                "contact_name": client.contact_name if client else "-",
                "title": q.title,
                "status": q.status.value,
                "subtotal": str(q.subtotal),
                "total_amount": str(q.total_amount),
                "estimated_cost": str(q.estimated_cost),
                "notes": q.notes or "",
                "has_project": q.project is not None,
                "project_code": q.project.project_code if q.project else None,
            }
        )
    return result


@app.post("/api/quotations", status_code=201)
def create_quotation(
    payload: QuotationCreate,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM, UserRole.SALES)),
    db: Session = Depends(get_db),
):
    existing = db.scalar(select(Quotation).where(Quotation.quote_number == payload.quote_number.strip()))
    if existing:
        raise HTTPException(status_code=400, detail="報價單號已存在")

    client = db.scalar(select(Client).where(Client.name == payload.client_name.strip()))
    if not client:
        client = Client(
            name=payload.client_name.strip(),
            tax_id=payload.client_tax_id.strip() if payload.client_tax_id else None,
            contact_name=payload.contact_name.strip() if payload.contact_name else None,
            payment_terms_days=30,
        )
        db.add(client)
        db.flush()
    else:
        if payload.client_tax_id and not client.tax_id:
            client.tax_id = payload.client_tax_id.strip()
        if payload.contact_name and not client.contact_name:
            client.contact_name = payload.contact_name.strip()

    tax_rate = Decimal("0.0500")
    total_amount = (payload.subtotal * (Decimal("1.0000") + tax_rate)).quantize(Decimal("0.01"))

    quote = Quotation(
        quote_number=payload.quote_number.strip(),
        client_id=client.id,
        title=payload.title.strip(),
        status=payload.status,
        subtotal=payload.subtotal,
        tax_rate=tax_rate,
        total_amount=total_amount,
        estimated_cost=payload.estimated_cost,
        notes=payload.notes,
    )
    db.add(quote)
    write_audit(db, user, "建立案源／報價單", quote.quote_number, f"客戶：{client.name}，階段：{payload.status.value}")
    db.commit()
    return {"id": quote.id}


@app.patch("/api/quotations/{quotation_id}/status")
def update_quotation_status(
    quotation_id: int,
    payload: QuotationStatusUpdate,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM, UserRole.SALES)),
    db: Session = Depends(get_db),
):
    quote = db.scalar(select(Quotation).where(Quotation.id == quotation_id))
    if not quote:
        raise HTTPException(status_code=404, detail="報價單不存在")
    old_status = quote.status.value
    quote.status = payload.status
    write_audit(db, user, "更新案源階段", quote.quote_number, f"{old_status} -> {payload.status.value}")
    db.commit()
    return {"status": quote.status.value}


@app.post("/api/quotations/convert-to-project", status_code=201)
def convert_quotation_to_project(
    payload: ConvertQuotationRequest,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM, UserRole.SALES)),
    db: Session = Depends(get_db),
):
    quote = db.scalar(select(Quotation).where(Quotation.id == payload.quotation_id))
    if not quote:
        raise HTTPException(status_code=404, detail="報價單不存在")
    if quote.project:
        raise HTTPException(status_code=400, detail="此報價單已建立專案")

    existing_code = db.scalar(select(Project).where(Project.project_code == payload.project_code.strip()))
    if existing_code:
        raise HTTPException(status_code=400, detail="專案編號已存在")

    quote.status = QuotationStatus.APPROVED
    project = Project(
        project_code=payload.project_code.strip(),
        name=payload.project_name.strip(),
        client_id=quote.client_id,
        quotation_id=quote.id,
        pm_id=user.id,
        status=ProjectStatus.IN_PROGRESS,
        contract_amount=quote.subtotal,
        budget_cost=quote.estimated_cost,
        start_date=date.today(),
    )
    db.add(project)
    write_audit(db, user, "報價轉專案", project.project_code, f"來源報價單：{quote.quote_number}")
    db.commit()
    db.refresh(project)
    return {"id": project.id}


@app.get("/api/projects")
def list_projects(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    projects = db.scalars(select(Project).order_by(Project.id.desc())).all()
    result = []
    for p in projects:
        client = db.scalar(select(Client).where(Client.id == p.client_id))
        result.append(
            {
                "id": p.id,
                "project_code": p.project_code,
                "name": p.name,
                "client_name": client.name if client else "",
                "status": p.status.value,
            }
        )
    return result


@app.get("/api/portfolio/summary")
def get_portfolio_summary(
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM, UserRole.AUDITOR)),
    db: Session = Depends(get_db),
):
    projects = db.scalars(select(Project).order_by(Project.id.desc())).all()
    today = date.today()
    items = []
    for p in projects:
        client = db.scalar(select(Client).where(Client.id == p.client_id))
        prof = calculate_project_profitability(db, p.id)
        invoices = db.scalars(
            select(Invoice).where(
                Invoice.project_id == p.id,
                Invoice.status.notin_([InvoiceStatus.DRAFT, InvoiceStatus.CANCELLED]),
            )
        ).all()
        unpaid_total = Decimal("0.00")
        overdue_count = 0
        for inv in invoices:
            paid_sum = sum((Decimal(pay.amount) for pay in inv.payments), Decimal("0.00"))
            base = Decimal(inv.total_with_tax) if Decimal(inv.total_with_tax) > 0 else Decimal(inv.amount)
            unpaid = max(base - paid_sum, Decimal("0.00"))
            unpaid_total += unpaid
            if unpaid > 0 and inv.due_date < today:
                overdue_count += 1

        items.append(
            {
                "id": p.id,
                "project_code": p.project_code,
                "name": p.name,
                "client_name": client.name if client else "-",
                "status": p.status.value,
                "contract_amount": str(prof.contract_amount),
                "total_cost": str(prof.total_cost),
                "budget_cost": str(prof.budget_cost),
                "budget_utilization": str(prof.budget_utilization) if prof.budget_utilization is not None else None,
                "is_over_budget": prof.is_over_budget,
                "contract_gross_profit": str(prof.contract_gross_profit),
                "contract_gross_margin": str(prof.contract_gross_margin) if prof.contract_gross_margin is not None else None,
                "collected_amount": str(prof.collected_amount),
                "unpaid_receivable": str(unpaid_total),
                "overdue_count": overdue_count,
            }
        )
    return items


@app.post("/api/projects/{project_id}/change-orders", status_code=201)
def add_change_order(
    project_id: int,
    payload: ChangeOrderCreate,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM)),
    db: Session = Depends(get_db),
):
    project = db.scalar(select(Project).where(Project.id == project_id))
    if not project:
        raise HTTPException(status_code=404, detail="專案不存在")

    co = ChangeOrder(
        project_id=project_id,
        co_number=payload.co_number.strip(),
        title=payload.title.strip(),
        amount_delta=payload.amount_delta,
        cost_delta=payload.cost_delta,
        approved_date=payload.approved_date,
        note=payload.note,
    )
    db.add(co)
    project.contract_amount = Decimal(project.contract_amount) + payload.amount_delta
    project.budget_cost = Decimal(project.budget_cost) + payload.cost_delta

    write_audit(
        db,
        user,
        "專案追加變更單",
        f"{project.project_code} / {co.co_number}",
        f"{co.title}：合約調整 {payload.amount_delta}，預算調整 {payload.cost_delta}",
    )
    db.commit()
    return {"id": co.id}


@app.get("/api/projects/{project_id}/overview")
def get_project_overview(
    project_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    project = db.scalar(select(Project).where(Project.id == project_id))
    if not project:
        raise HTTPException(status_code=404, detail="專案不存在")

    client = db.scalar(select(Client).where(Client.id == project.client_id))
    users = db.scalars(select(User).where(User.is_active.is_(True))).all()
    user_map = {u.id: u for u in users}

    is_staff = user.role == UserRole.STAFF
    is_sales = user.role == UserRole.SALES
    can_view_rates = user.role in (UserRole.ADMIN, UserRole.FINANCE, UserRole.AUDITOR)

    if is_sales:
        return {
            "role": user.role.value,
            "project": {
                "id": project.id,
                "project_code": project.project_code,
                "name": project.name,
                "client_name": client.name if client else "-",
                "client_tax_id": client.tax_id if client else "-",
                "status": project.status.value,
                "contract_amount": str(project.contract_amount),
                "budget_cost": str(project.budget_cost),
            },
            "timesheets": [],
        }

    ts_query = select(Timesheet).where(Timesheet.project_id == project_id).order_by(Timesheet.work_date.desc())
    if is_staff:
        ts_query = ts_query.where(Timesheet.user_id == user.id)
    timesheets = db.scalars(ts_query).all()

    if is_staff:
        return {
            "role": user.role.value,
            "project": {
                "id": project.id,
                "project_code": project.project_code,
                "name": project.name,
                "client_name": client.name if client else "-",
                "status": project.status.value,
            },
            "timesheets": [
                {
                    "id": ts.id,
                    "user_name": user.name,
                    "work_date": ts.work_date.isoformat(),
                    "hours": str(ts.hours),
                    "hourly_rate_snapshot": None,
                    "line_cost": None,
                    "note": ts.note or "",
                }
                for ts in timesheets
            ],
        }

    prof = calculate_project_profitability(db, project_id)
    costs = db.scalars(
        select(ProjectCost).where(ProjectCost.project_id == project_id).order_by(ProjectCost.incurred_date.desc())
    ).all()
    invoices = db.scalars(
        select(Invoice).where(Invoice.project_id == project_id).order_by(Invoice.due_date.asc())
    ).all()
    change_orders = db.scalars(
        select(ChangeOrder).where(ChangeOrder.project_id == project_id).order_by(ChangeOrder.approved_date.desc())
    ).all()

    today = date.today()
    invoice_list = []
    for inv in invoices:
        paid_sum = sum((Decimal(p.amount) for p in inv.payments), Decimal("0.00"))
        receivable_base = Decimal(inv.total_with_tax) if Decimal(inv.total_with_tax) > 0 else Decimal(inv.amount)
        unpaid = max(receivable_base - paid_sum, Decimal("0.00"))
        is_overdue = (
            inv.status not in (InvoiceStatus.PAID, InvoiceStatus.CANCELLED, InvoiceStatus.DRAFT)
            and unpaid > 0
            and inv.due_date < today
        )
        invoice_list.append(
            {
                "id": inv.id,
                "invoice_number": inv.invoice_number,
                "gui_number": inv.gui_number or "-",
                "milestone_label": inv.milestone_label or "-",
                "amount": str(inv.amount),
                "tax_amount": str(inv.tax_amount),
                "total_with_tax": str(receivable_base),
                "paid_amount": str(paid_sum),
                "unpaid_amount": str(unpaid),
                "issue_date": inv.issue_date.isoformat(),
                "due_date": inv.due_date.isoformat(),
                "is_overdue": is_overdue,
                "status": inv.status.value,
                "void_reason": inv.void_reason or "",
            }
        )

    return {
        "role": user.role.value,
        "can_view_rates": can_view_rates,
        "project": {
            "id": project.id,
            "project_code": project.project_code,
            "name": project.name,
            "client_name": client.name if client else "-",
            "client_tax_id": client.tax_id if client else "-",
            "status": project.status.value,
            "start_date": project.start_date.isoformat() if project.start_date else None,
            "due_date": project.due_date.isoformat() if project.due_date else None,
        },
        "profitability": {
            "contract_amount": str(prof.contract_amount),
            "budget_cost": str(prof.budget_cost),
            "total_hours": str(prof.total_hours),
            "labor_cost": str(prof.labor_cost),
            "direct_cost": str(prof.direct_cost),
            "total_cost": str(prof.total_cost),
            "invoiced_amount": str(prof.invoiced_amount),
            "collected_amount": str(prof.collected_amount),
            "contract_gross_profit": str(prof.contract_gross_profit),
            "contract_gross_margin": str(prof.contract_gross_margin) if prof.contract_gross_margin is not None else None,
            "invoiced_gross_profit": str(prof.invoiced_gross_profit),
            "invoiced_gross_margin": str(prof.invoiced_gross_margin) if prof.invoiced_gross_margin is not None else None,
            "collected_gross_profit": str(prof.collected_gross_profit),
            "collected_gross_margin": str(prof.collected_gross_margin) if prof.collected_gross_margin is not None else None,
            "budget_remaining": str(prof.budget_remaining),
            "budget_utilization": str(prof.budget_utilization) if prof.budget_utilization is not None else None,
            "is_over_budget": prof.is_over_budget,
        },
        "change_orders": [
            {
                "id": co.id,
                "co_number": co.co_number,
                "title": co.title,
                "amount_delta": str(co.amount_delta),
                "cost_delta": str(co.cost_delta),
                "approved_date": co.approved_date.isoformat(),
                "note": co.note or "",
            }
            for co in change_orders
        ],
        "users": [
            {
                "id": u.id,
                "name": u.name,
                "hourly_rate": str(u.hourly_rate) if can_view_rates else None,
            }
            for u in users
        ],
        "timesheets": [
            {
                "id": ts.id,
                "user_name": user_map[ts.user_id].name if ts.user_id in user_map else f"User#{ts.user_id}",
                "work_date": ts.work_date.isoformat(),
                "hours": str(ts.hours),
                "hourly_rate_snapshot": str(ts.hourly_rate_snapshot) if can_view_rates else None,
                "line_cost": str((Decimal(ts.hours) * Decimal(ts.hourly_rate_snapshot)).quantize(Decimal("0.01"))),
                "note": ts.note or "",
            }
            for ts in timesheets
        ],
        "costs": [
            {
                "id": c.id,
                "category": c.category,
                "title": c.title,
                "amount": str(c.amount),
                "tax_amount": str(c.tax_amount),
                "incurred_date": c.incurred_date.isoformat(),
                "vendor_name": c.vendor_name or "-",
                "receipt_no": c.receipt_no or "-",
            }
            for c in costs
        ],
        "invoices": invoice_list,
    }


@app.post("/api/projects/{project_id}/timesheets", status_code=201)
def add_timesheet(
    project_id: int,
    payload: TimesheetCreate,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM, UserRole.STAFF)),
    db: Session = Depends(get_db),
):
    project = db.scalar(select(Project).where(Project.id == project_id))
    if not project:
        raise HTTPException(status_code=404, detail="專案不存在")

    if user.role == UserRole.STAFF:
        target_user = user
        rate_snapshot = Decimal(user.hourly_rate)
    else:
        clean_name = (payload.user_name or user.name).strip()
        target_user = db.scalar(select(User).where(User.name == clean_name))
        if not target_user:
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", clean_name).strip("_").lower() or f"u{project_id}"
            email = f"{slug}_{int(datetime.now().timestamp())}@local.erp"
            default_rate = payload.hourly_rate if payload.hourly_rate is not None else Decimal("700.00")
            target_user = User(
                name=clean_name,
                email=email,
                password_hash=hash_pw("1234"),
                role=UserRole.STAFF,
                hourly_rate=default_rate,
            )
            db.add(target_user)
            db.flush()
        rate_snapshot = payload.hourly_rate if payload.hourly_rate is not None else Decimal(target_user.hourly_rate)

    ts = Timesheet(
        project_id=project_id,
        user_id=target_user.id,
        work_date=payload.work_date,
        hours=payload.hours,
        hourly_rate_snapshot=rate_snapshot,
        note=payload.note,
    )
    db.add(ts)
    write_audit(db, user, "登記工時", project.project_code, f"成員：{target_user.name}，工時：{payload.hours}hr")
    db.commit()
    return {"id": ts.id}


@app.post("/api/projects/{project_id}/costs", status_code=201)
def add_cost(
    project_id: int,
    payload: CostCreate,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM)),
    db: Session = Depends(get_db),
):
    project = db.scalar(select(Project).where(Project.id == project_id))
    if not project:
        raise HTTPException(status_code=404, detail="專案不存在")

    cost = ProjectCost(
        project_id=project_id,
        category=payload.category.strip(),
        title=payload.title.strip(),
        amount=payload.amount,
        tax_amount=payload.tax_amount,
        incurred_date=payload.incurred_date,
        vendor_name=payload.vendor_name,
        receipt_no=payload.receipt_no,
        note=payload.note,
    )
    db.add(cost)
    write_audit(db, user, "新增專案成本", project.project_code, f"{payload.title}：${payload.amount}")
    db.commit()
    return {"id": cost.id}


@app.post("/api/projects/{project_id}/invoices", status_code=201)
def add_invoice(
    project_id: int,
    payload: InvoiceCreate,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE)),
    db: Session = Depends(get_db),
):
    project = db.scalar(select(Project).where(Project.id == project_id))
    if not project:
        raise HTTPException(status_code=404, detail="專案不存在")

    tax_amt = (payload.amount * Decimal("0.05")).quantize(Decimal("0.01")) if payload.include_tax else Decimal("0.00")
    total_with_tax = payload.amount + tax_amt

    inv = Invoice(
        invoice_number=payload.invoice_number.strip(),
        gui_number=payload.gui_number.strip() if payload.gui_number else None,
        project_id=project_id,
        milestone_label=payload.milestone_label,
        amount=payload.amount,
        tax_amount=tax_amt,
        total_with_tax=total_with_tax,
        issue_date=payload.issue_date,
        due_date=payload.due_date,
        status=InvoiceStatus.ISSUED,
    )
    db.add(inv)
    write_audit(db, user, "開立請款單", inv.invoice_number, f"未稅 ${payload.amount} / 含稅 ${total_with_tax}")
    db.commit()
    return {"id": inv.id}


@app.post("/api/invoices/{invoice_id}/void")
def void_invoice(
    invoice_id: int,
    payload: VoidInvoiceRequest,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE)),
    db: Session = Depends(get_db),
):
    inv = db.scalar(select(Invoice).where(Invoice.id == invoice_id))
    if not inv:
        raise HTTPException(status_code=404, detail="請款單不存在")
    if inv.status == InvoiceStatus.CANCELLED:
        raise HTTPException(status_code=400, detail="此請款單已作廢")
    if len(inv.payments) > 0:
        raise HTTPException(status_code=400, detail="已有收款紀錄，無法直接作廢")

    inv.status = InvoiceStatus.CANCELLED
    inv.void_reason = payload.reason.strip()
    write_audit(db, user, "作廢請款單", inv.invoice_number, f"原因：{inv.void_reason}")
    db.commit()
    return {"status": inv.status.value}


@app.post("/api/invoices/{invoice_id}/payments", status_code=201)
def add_payment(
    invoice_id: int,
    payload: PaymentCreate,
    user: User = Depends(require_write_roles(UserRole.ADMIN, UserRole.FINANCE)),
    db: Session = Depends(get_db),
):
    inv = db.scalar(select(Invoice).where(Invoice.id == invoice_id))
    if not inv:
        raise HTTPException(status_code=404, detail="請款單不存在")
    if inv.status == InvoiceStatus.CANCELLED:
        raise HTTPException(status_code=400, detail="已作廢的請款單無法入帳")

    payment = InvoicePayment(
        invoice_id=invoice_id,
        paid_date=payload.paid_date,
        amount=payload.amount,
        bank_fee=payload.bank_fee,
        payment_method=payload.payment_method,
        note=payload.note,
    )
    db.add(payment)
    db.flush()

    receivable_base = Decimal(inv.total_with_tax) if Decimal(inv.total_with_tax) > 0 else Decimal(inv.amount)
    total_paid = sum((Decimal(p.amount) for p in inv.payments), Decimal("0.00"))
    if total_paid >= receivable_base:
        inv.status = InvoiceStatus.PAID
    elif total_paid > Decimal("0.00"):
        inv.status = InvoiceStatus.PARTIALLY_PAID

    write_audit(db, user, "收款入帳", inv.invoice_number, f"入帳金額：${payload.amount}")
    db.commit()
    return {"invoice_status": inv.status.value, "total_paid": str(total_paid)}


@app.get("/api/audit-logs")
def list_audit_logs(
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.AUDITOR)),
    db: Session = Depends(get_db),
):
    logs = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(30)).all()
    return [
        {
            "created_at": log.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            "user_name": log.user_name,
            "user_role": log.user_role,
            "action": log.action,
            "target": log.target,
            "detail": log.detail or "",
        }
        for log in logs
    ]


@app.get("/api/projects/{project_id}/report.csv")
def export_project_report_csv(
    project_id: int,
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.FINANCE, UserRole.PM, UserRole.AUDITOR)),
    db: Session = Depends(get_db),
):
    project = db.scalar(select(Project).where(Project.id == project_id))
    if not project:
        raise HTTPException(status_code=404, detail="專案不存在")

    client = db.scalar(select(Client).where(Client.id == project.client_id))
    prof = calculate_project_profitability(db, project_id)
    invoices = db.scalars(select(Invoice).where(Invoice.project_id == project_id)).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["專案毛利與收款報表"])
    writer.writerow(["專案編號", project.project_code, "專案名稱", project.name, "客戶", client.name if client else "-"])
    writer.writerow([])
    writer.writerow(["指標項目", "數值"])
    writer.writerow(["合約總金額（未稅）", prof.contract_amount])
    writer.writerow(["預算成本", prof.budget_cost])
    writer.writerow(["累計工時 (hr)", prof.total_hours])
    writer.writerow(["人力成本", prof.labor_cost])
    writer.writerow(["直接成本", prof.direct_cost])
    writer.writerow(["總已發生成本", prof.total_cost])
    writer.writerow(["已開立請款（未稅）", prof.invoiced_amount])
    writer.writerow(["已實收金額", prof.collected_amount])
    writer.writerow(["合約預估毛利", prof.contract_gross_profit])
    writer.writerow(["已請款毛利", prof.invoiced_gross_profit])
    writer.writerow(["已收款毛利", prof.collected_gross_profit])
    writer.writerow([])
    writer.writerow(["請款單號", "發票號碼", "里程碑", "未稅金額", "營業稅", "含稅總額", "已收金額", "狀態"])
    for inv in invoices:
        paid_sum = sum((Decimal(p.amount) for p in inv.payments), Decimal("0.00"))
        writer.writerow(
            [
                inv.invoice_number,
                inv.gui_number or "-",
                inv.milestone_label or "-",
                inv.amount,
                inv.tax_amount,
                inv.total_with_tax,
                paid_sum,
                inv.status.value,
            ]
        )

    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    filename = f"{project.project_code}_profit_report.csv"
    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )