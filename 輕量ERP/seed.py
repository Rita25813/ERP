import hashlib
from datetime import date, timedelta
from decimal import Decimal

from database import SessionLocal, init_db
from models import (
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


def hash_pw(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def run_seed() -> None:
    init_db()
    db = SessionLocal()
    try:
        if db.query(Project).count() > 0:
            print("已有測試資料，略過建立。")
            return

        admin = User(
            name="王總監(管理員)",
            email="admin@example.com",
            password_hash=hash_pw("1234"),
            role=UserRole.ADMIN,
            hourly_rate=Decimal("1200.00"),
        )
        finance = User(
            name="張會計(財務)",
            email="finance@example.com",
            password_hash=hash_pw("1234"),
            role=UserRole.FINANCE,
            hourly_rate=Decimal("850.00"),
        )
        pm = User(
            name="林經理(PM)",
            email="pm@example.com",
            password_hash=hash_pw("1234"),
            role=UserRole.PM,
            hourly_rate=Decimal("900.00"),
        )
        sales = User(
            name="周業務(商務)",
            email="sales@example.com",
            password_hash=hash_pw("1234"),
            role=UserRole.SALES,
            hourly_rate=Decimal("800.00"),
        )
        dev = User(
            name="陳工程師(Staff)",
            email="dev@example.com",
            password_hash=hash_pw("1234"),
            role=UserRole.STAFF,
            hourly_rate=Decimal("700.00"),
        )
        auditor = User(
            name="許稽核(查帳)",
            email="auditor@example.com",
            password_hash=hash_pw("1234"),
            role=UserRole.AUDITOR,
            hourly_rate=Decimal("1000.00"),
        )
        db.add_all([admin, finance, pm, sales, dev, auditor])
        db.flush()

        client1 = Client(
            name="星辰智慧物流股份有限公司",
            tax_id="24567890",
            contact_name="王副理",
            contact_email="wang@starlog.example.com",
            payment_terms_days=30,
        )
        client2 = Client(
            name="晨曦生技醫療顧問有限公司",
            tax_id="53129876",
            contact_name="李主任",
            contact_email="lee@dawnmed.example.com",
            payment_terms_days=30,
        )
        db.add_all([client1, client2])
        db.flush()

        quote1 = Quotation(
            quote_number="Q-2026-001",
            client_id=client1.id,
            title="倉儲可視化與排程系統建置案",
            status=QuotationStatus.APPROVED,
            subtotal=Decimal("300000.00"),
            tax_rate=Decimal("0.0500"),
            total_amount=Decimal("315000.00"),
            estimated_cost=Decimal("180000.00"),
            notes="已簽約並轉正式專案執行",
        )
        quote2 = Quotation(
            quote_number="Q-2026-002",
            client_id=client2.id,
            title="臨床排班與數據儀表板整合案",
            status=QuotationStatus.NEGOTIATING,
            subtotal=Decimal("420000.00"),
            tax_rate=Decimal("0.0500"),
            total_amount=Decimal("441000.00"),
            estimated_cost=Decimal("240000.00"),
            notes="客戶審閱報價細項中，預計下週確認",
        )
        db.add_all([quote1, quote2])
        db.flush()

        project = Project(
            project_code="PRJ-2026-01",
            name="倉儲可視化與排程系統建置案",
            client_id=client1.id,
            quotation_id=quote1.id,
            pm_id=pm.id,
            status=ProjectStatus.IN_PROGRESS,
            contract_amount=Decimal("350000.00"),
            budget_cost=Decimal("200000.00"),
            start_date=date(2026, 10, 1),
            due_date=date(2026, 12, 20),
        )
        db.add(project)
        db.flush()

        db.add(
            ChangeOrder(
                project_id=project.id,
                co_number="CO-2026-01",
                title="追加電子看板大螢幕推播模組",
                amount_delta=Decimal("50000.00"),
                cost_delta=Decimal("20000.00"),
                approved_date=date(2026, 11, 10),
                note="客戶確認追加第一期擴充功能",
            )
        )

        db.add_all(
            [
                Timesheet(
                    project_id=project.id,
                    user_id=pm.id,
                    work_date=date(2026, 10, 15),
                    hours=Decimal("12.00"),
                    hourly_rate_snapshot=pm.hourly_rate,
                    note="需求訪談與里程碑控管",
                ),
                Timesheet(
                    project_id=project.id,
                    user_id=dev.id,
                    work_date=date(2026, 11, 5),
                    hours=Decimal("60.00"),
                    hourly_rate_snapshot=dev.hourly_rate,
                    note="排程演算法與 API 開發",
                ),
            ]
        )

        db.add(
            ProjectCost(
                project_id=project.id,
                category="雲端/軟體",
                title="測試伺服器與地圖圖資 API",
                amount=Decimal("12000.00"),
                tax_amount=Decimal("600.00"),
                incurred_date=date(2026, 10, 10),
                vendor_name="雲端服務商",
                receipt_no="AB-11223344",
            )
        )

        inv1 = Invoice(
            invoice_number="INV-2026-001",
            gui_number="CD-88776655",
            project_id=project.id,
            milestone_label="第一期簽約款（50%）",
            amount=Decimal("150000.00"),
            tax_amount=Decimal("7500.00"),
            total_with_tax=Decimal("157500.00"),
            issue_date=date(2026, 10, 5),
            due_date=date(2026, 11, 4),
            status=InvoiceStatus.PAID,
        )
        inv2 = Invoice(
            invoice_number="INV-2026-002",
            gui_number="CD-88776699",
            project_id=project.id,
            milestone_label="第二期測試驗收款（30%）",
            amount=Decimal("90000.00"),
            tax_amount=Decimal("4500.00"),
            total_with_tax=Decimal("94500.00"),
            issue_date=date(2026, 11, 1),
            due_date=date.today() - timedelta(days=5),
            status=InvoiceStatus.ISSUED,
        )
        db.add_all([inv1, inv2])
        db.flush()

        db.add(
            InvoicePayment(
                invoice_id=inv1.id,
                paid_date=date(2026, 10, 28),
                amount=Decimal("157500.00"),
                payment_method="匯款",
            )
        )

        db.commit()
        print("企業版接案完整測試資料建立完成！")
    finally:
        db.close()


if __name__ == "__main__":
    run_seed()