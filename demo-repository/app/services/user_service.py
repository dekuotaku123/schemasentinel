from app.repositories.audit_repository import AuditRepository
from app.repositories.user_repository import UserRepository


class UserService:
    def __init__(self, session):
        self.users = UserRepository(session)
        self.audit = AuditRepository(session)

    def register(self, email: str, full_name: str):
        user = self.users.create(email, full_name)
        self.audit.record(None, "user.register")
        return user

    def find_by_email(self, email: str):
        return self.users.get_by_email(email)

    def mailing_list(self):
        return self.users.list_emails()
