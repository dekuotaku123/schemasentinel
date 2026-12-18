from app.repositories.order_repository import OrderRepository
from app.repositories.payment_repository import PaymentRepository


class OrderService:
    def __init__(self, session):
        self.orders = OrderRepository(session)
        self.payments = PaymentRepository(session)

    def place(self, user_id: int, total: float, currency: str, notes: str | None = None):
        return self.orders.create(user_id, total, currency, notes)

    def outstanding(self, order_id: int) -> float:
        order = self.orders.get(order_id)
        paid = self.payments.total_paid(order_id)
        return float(order.total) - float(paid)

    def summary_for_support(self):
        return self.orders.totals_with_email()
