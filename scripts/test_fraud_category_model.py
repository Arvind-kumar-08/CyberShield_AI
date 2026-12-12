from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable, CreateIndex

from app.models import FraudCategory


def test_model():

    configure_mappers()

    financial_fraud = FraudCategory(
        name="Financial Fraud",
        slug="financial-fraud",
    )

    upi_fraud = FraudCategory(
        name="UPI Fraud",
        slug="upi-fraud",
        parent_id=financial_fraud.id,
    )

    qr_fraud = FraudCategory(
        name="QR Code Fraud",
        slug="qr-code-fraud",
        parent_id=upi_fraud.id,
    )

    upi_fraud.parent = financial_fraud
    qr_fraud.parent = upi_fraud

    assert financial_fraud.parent_id is None

    assert upi_fraud.parent is financial_fraud

    assert upi_fraud in financial_fraud.children

    assert qr_fraud in upi_fraud.children

    assert qr_fraud.parent.parent is financial_fraud

    print("Fraud category model verified")
    print("Self-referencing relationship verified")
    print("Multi-level hierarchy verified")

    print("\nGenerated PostgreSQL DDL:\n")

    print(
        CreateTable(
            FraudCategory.__table__
        ).compile(
            dialect=postgresql.dialect()
        )
    )

    print("\nGenerated indexes:\n")

    for index in FraudCategory.__table__.indexes:

        print(
            CreateIndex(index).compile(
                dialect=postgresql.dialect()
            )
        )


if __name__ == "__main__":
    test_model()