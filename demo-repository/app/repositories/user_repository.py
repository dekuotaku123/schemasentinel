from sqlalchemy import select, text, update

from app.models.base import User


class UserRepository:
    def __init__(self, session):
        self.session = session

    def get(self, user_id: int) -> User | None:
        return self.session.get(User, user_id)

    def get_by_email(self, email: str):
        return self.session.execute(
            text("SELECT id, email, full_name FROM users WHERE email = :email"), {"email": email}
        ).first()

    def list_emails(self):
        stmt = select(User.email).order_by(User.email)
        return self.session.execute(stmt).scalars().all()

    def create(self, email: str, full_name: str) -> User:
        user = User(email=email, full_name=full_name)
        self.session.add(user)
        return user

    def update_name(self, user_id: int, full_name: str) -> None:
        self.session.execute(update(User).where(User.id == user_id).values(full_name=full_name))

    def bio_length(self, user_id: int):
        return self.session.execute(text("SELECT length(bio) FROM users WHERE id = :id"), {"id": user_id}).scalar()
