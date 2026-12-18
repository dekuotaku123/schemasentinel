from sqlalchemy import text


class AuditRepository:
    def __init__(self, session):
        self.session = session

    def record(self, user_id: int | None, action: str) -> None:
        self.session.execute(
            text("INSERT INTO audit_log (user_id, action) VALUES (:user_id, :action)"), {"user_id": user_id, "action": action}
        )

    def recent_for_user(self, user_id: int):
        return self.session.execute(
            text("SELECT id, action, created_at FROM audit_log WHERE user_id = :uid ORDER BY id DESC LIMIT 50"), {"uid": user_id}
        ).all()
