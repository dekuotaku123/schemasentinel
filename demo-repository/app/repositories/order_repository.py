from sqlalchemy import select, text

from app.models.base import Order


class OrderRepository:
    def __init__(self, session):
        self.session = session

    def get(self, order_id: int) -> Order | None:
        return self.session.get(Order, order_id)

    def for_user(self, user_id: int):
        stmt = select(Order).where(Order.user_id == user_id).order_by(Order.created_at.desc())
        return self.session.execute(stmt).scalars().all()

    def create(self, user_id: int, total: float, currency: str, notes: str | None = None) -> Order:
        order = Order(user_id=user_id, total=total, currency=currency, notes=notes)
        self.session.add(order)
        return order

    def notes_for(self, order_id: int):
        return self.session.execute(text("SELECT notes FROM orders WHERE id = :id"), {"id": order_id}).scalar()

    def totals_with_email(self):
        return self.session.execute(
            text(
                """
                SELECT o.id, o.total, o.currency, u.email
                FROM orders o
                JOIN users u ON u.id = o.user_id
                ORDER BY o.id
                """
            )
        ).all()
