from sqlalchemy import select, text

from app.models.base import Payment


class PaymentRepository:
    def __init__(self, session):
        self.session = session

    def for_order(self, order_id: int):
        stmt = select(Payment).where(Payment.order_id == order_id)
        return self.session.execute(stmt).scalars().all()

    def record(self, order_id: int, amount: float, method: str, reference: str | None = None) -> Payment:
        payment = Payment(order_id=order_id, amount=amount, method=method, reference=reference)
        self.session.add(payment)
        return payment

    def total_paid(self, order_id: int):
        return self.session.execute(
            text("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE order_id = :id"), {"id": order_id}
        ).scalar()
