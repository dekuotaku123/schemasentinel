from sqlalchemy import select, text, update

from app.models.base import User

LIST_SQL = "SELECT id, email, full_name FROM users WHERE email = :email"


class UserRepository:
    def __init__(self, session):
        self.session = session

    def get_by_email(self, email: str):
        return self.session.execute(text(LIST_SQL), {"email": email}).first()

    def find_user(self, user_id: int) -> User | None:
        return self.session.get(User, user_id)

    def list_emails(self):
        stmt = select(User.email).where(User.full_name.is_not(None)).order_by(User.email)
        return self.session.execute(stmt).scalars().all()

    def rename(self, user_id: int, name: str):
        self.session.execute(update(User).where(User.id == user_id).values(full_name=name))

    def create(self, email: str, name: str):
        u = User(email=email, full_name=name)
        self.session.add(u)
        return u

    def search_dynamic(self, column: str, value: str):
        sql = f"SELECT * FROM users WHERE {column} = '{value}'"
        return self.session.execute(text(sql))

    def search_table(self, table: str):
        return self.session.execute(text("SELECT id FROM " + table))

    def bio_length(self, user_id: int):
        return self.session.execute(text("SELECT length(bio) FROM users WHERE id = :id"), {"id": user_id}).scalar()

    def order_totals(self):
        q = """
            SELECT o.id, o.total, u.email
            FROM orders o JOIN users u ON u.id = o.user_id
            WHERE o.notes IS NOT NULL
        """
        return self.session.execute(text(q)).all()
