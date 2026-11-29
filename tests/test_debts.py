import unittest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.core.database import Base, ensure_schema_migrations
from app.core.security import AuthUser
from models import Debt
from app.api.v1.debts import create_debt, list_debts, reorder_debts, update_debt
from app.services.debt_service import calculate_debt_schedule
from schemas import DebtCreate, DebtReorder, DebtUpdate

USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"


class TestDebtsFeatureAndReorder(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = self.Session()
        self.user_a = AuthUser(id=USER_A, email="a@example.com")
        self.user_b = AuthUser(id=USER_B, email="b@example.com")

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)

    def test_debt_ordering_reorder_and_isolation(self):
        d1 = Debt(id=1, user_id=USER_A, name="Divida 1", total_amount=100.0, paid_amount=0.0, display_order=0)
        d2 = Debt(id=2, user_id=USER_A, name="Divida 2", total_amount=200.0, paid_amount=0.0, display_order=1)
        d3 = Debt(id=3, user_id=USER_A, name="Divida 3", total_amount=300.0, paid_amount=0.0, display_order=2)
        d4 = Debt(id=4, user_id=USER_B, name="Divida Outro", total_amount=400.0, paid_amount=0.0, display_order=0)
        self.db.add_all([d1, d2, d3, d4])
        self.db.commit()

        debts_a = list_debts(current_user=self.user_a, db=self.db)
        self.assertEqual([d["id"] for d in debts_a], [1, 2, 3])

        debts_b = list_debts(current_user=self.user_b, db=self.db)
        self.assertEqual([d["id"] for d in debts_b], [4])

        reorder_debts(data=DebtReorder(debt_ids=[3, 1, 2, 4]), current_user=self.user_a, db=self.db)

        debts_after = list_debts(current_user=self.user_a, db=self.db)
        self.assertEqual([d["id"] for d in debts_after], [3, 1, 2])
        self.assertEqual(debts_after[0]["display_order"], 0)
        self.assertEqual(debts_after[1]["display_order"], 1)
        self.assertEqual(debts_after[2]["display_order"], 2)

        debts_b_after = list_debts(current_user=self.user_b, db=self.db)
        self.assertEqual(debts_b_after[0]["display_order"], 0)

    def test_interest_free_auto_calculates_installments_when_greater_than_one(self):
        # Sem juros e parcelas > 1: calcula valor total / numero de parcelas automaticamente
        created = create_debt(
            data=DebtCreate(
                name="Compra Cartao Sem Juros",
                total_amount=1500.0,
                installments=6,
                remaining_installments=6,
                has_interest=False,
                interest_rate=2.5,  # deve ser ignorado/limpo pois has_interest=False
            ),
            current_user=self.user_a,
            db=self.db,
        )
        self.assertFalse(created["has_interest"])
        self.assertIsNone(created["interest_rate"])
        self.assertIsNone(created["interest_period"])
        self.assertIsNone(created["interest_type"])
        self.assertEqual(created["total_amount"], 1500.0)
        self.assertEqual(created["monthly_payment"], 250.0)

        # Sem juros e parcela unica (installments == 1): nao divide automaticamente se nao informado
        single = create_debt(
            data=DebtCreate(
                name="Divida Parcela Unica",
                total_amount=800.0,
                installments=1,
                has_interest=False,
            ),
            current_user=self.user_a,
            db=self.db,
        )
        self.assertIsNone(single["monthly_payment"])

    def test_compound_and_simple_interest_calculations(self):
        # Juros compostos (Tabela Price): R$ 10.000 em 12x a 2% a.m. -> PMT = 945.60, Total = 11347.20
        compound_monthly = calculate_debt_schedule(
            base_amount=10000.0,
            installments=12,
            has_interest=True,
            interest_rate=2.0,
            interest_period="monthly",
            interest_type="compound",
        )
        self.assertEqual(compound_monthly["monthly_payment"], 945.60)
        self.assertEqual(compound_monthly["total_amount"], 11347.20)
        self.assertEqual(compound_monthly["total_interest"], 1347.20)

        # Juros simples com taxa anual: R$ 1.000 em 10x a 24% a.a. (2% a.m.) -> Total = 1.200, PMT = 120.00
        simple_yearly = calculate_debt_schedule(
            base_amount=1000.0,
            installments=10,
            has_interest=True,
            interest_rate=24.0,
            interest_period="yearly",
            interest_type="simple",
        )
        self.assertEqual(simple_yearly["monthly_payment"], 120.00)
        self.assertEqual(simple_yearly["total_amount"], 1200.00)
        self.assertEqual(simple_yearly["total_interest"], 200.00)

    def test_create_with_interest_and_manual_adjustment_then_toggle_off(self):
        # 1. Criacao automatica com juros via API (sem passar monthly_payment)
        auto_debt = create_debt(
            data=DebtCreate(
                name="Emprestimo Pessoal",
                total_amount=10000.0,
                installments=12,
                remaining_installments=12,
                has_interest=True,
                interest_rate=2.0,
                interest_period="monthly",
                interest_type="compound",
            ),
            current_user=self.user_a,
            db=self.db,
        )
        self.assertTrue(auto_debt["has_interest"])
        self.assertEqual(auto_debt["principal_amount"], 10000.0)
        self.assertEqual(auto_debt["monthly_payment"], 945.60)
        self.assertEqual(auto_debt["total_amount"], 11347.20)

        # 2. Criacao com ajuste manual (ex: IOF incluso no contrato do banco)
        manual_debt = create_debt(
            data=DebtCreate(
                name="Financiamento c/ IOF",
                principal_amount=10000.0,
                total_amount=11520.0,
                monthly_payment=960.0,
                installments=12,
                remaining_installments=12,
                has_interest=True,
                interest_rate=2.0,
                interest_period="monthly",
                interest_type="compound",
            ),
            current_user=self.user_a,
            db=self.db,
        )
        self.assertEqual(manual_debt["monthly_payment"], 960.0)
        self.assertEqual(manual_debt["total_amount"], 11520.0)
        self.assertEqual(manual_debt["principal_amount"], 10000.0)

        # 3. Edicao desmarcando a opcao de juros -> limpa taxas e recalcula total / parcelas
        updated = update_debt(
            did=manual_debt["id"],
            data=DebtUpdate(
                total_amount=10000.0,
                installments=10,
                has_interest=False,
            ),
            current_user=self.user_a,
            db=self.db,
        )
        self.assertFalse(updated["has_interest"])
        self.assertIsNone(updated["interest_rate"])
        self.assertIsNone(updated["interest_period"])
        self.assertIsNone(updated["interest_type"])
        self.assertIsNone(updated["principal_amount"])
        self.assertEqual(updated["total_amount"], 10000.0)
        self.assertEqual(updated["monthly_payment"], 1000.0)

    def test_legacy_table_auto_migration_adds_missing_columns(self):
        legacy_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        with legacy_engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE debts (
                    id INTEGER PRIMARY KEY,
                    user_id VARCHAR NOT NULL,
                    name VARCHAR NOT NULL,
                    creditor VARCHAR,
                    total_amount FLOAT NOT NULL,
                    paid_amount FLOAT DEFAULT 0.0,
                    installments INTEGER,
                    remaining_installments INTEGER,
                    monthly_payment FLOAT,
                    interest_rate FLOAT,
                    due_day INTEGER,
                    due_date DATE,
                    active BOOLEAN DEFAULT 1,
                    notes TEXT,
                    display_order INTEGER DEFAULT 0,
                    created_at DATETIME
                )
            """))

        ensure_schema_migrations(legacy_engine)
        cols = {c["name"] for c in inspect(legacy_engine).get_columns("debts")}
        self.assertTrue({"principal_amount", "has_interest", "interest_period", "interest_type"}.issubset(cols))


if __name__ == "__main__":
    unittest.main()
