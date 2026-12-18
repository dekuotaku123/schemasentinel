from app.repositories.audit_repository import AuditRepository
from app.repositories.payment_repository import PaymentRepository


class PaymentService:
    def __init__(self, session):
        self.payments = PaymentRepository(session)
        self.audit = AuditRepository(session)

    def pay(self, order_id: int, amount: float, method: str, user_id: int | None = None):
        payment = self.payments.record(order_id, amount, method)
        self.audit.record(user_id, "payment.recorded")
        return payment
