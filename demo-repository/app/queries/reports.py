"""Hand-written reporting queries (raw SQL kept as module constants)."""

REVENUE_BY_CURRENCY = """
SELECT currency, SUM(total) AS revenue
FROM orders
GROUP BY currency
ORDER BY revenue DESC
"""

PAYMENTS_BY_METHOD = "SELECT method, COUNT(*) AS n, SUM(amount) AS amount FROM payments GROUP BY method"

CUSTOMER_LIFETIME_VALUE = """
SELECT u.id, u.full_name, SUM(o.total) AS lifetime_value
FROM users u
JOIN orders o ON o.user_id = u.id
GROUP BY u.id, u.full_name
ORDER BY lifetime_value DESC
LIMIT 100
"""


def revenue_by_currency(session):
    from sqlalchemy import text

    return session.execute(text(REVENUE_BY_CURRENCY)).all()


def payments_by_method(session):
    from sqlalchemy import text

    return session.execute(text(PAYMENTS_BY_METHOD)).all()


def customer_lifetime_value(session):
    from sqlalchemy import text

    return session.execute(text(CUSTOMER_LIFETIME_VALUE)).all()
