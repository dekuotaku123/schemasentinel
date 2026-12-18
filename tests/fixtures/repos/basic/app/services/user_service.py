from app.repositories.user_repository import UserRepository
from app.models.base import User


class UserService:
    def __init__(self, repo: UserRepository):
        self.repo = repo

    def register(self, email: str, name: str):
        return self.repo.create(email, name)

    def describe(self, user_id: int):
        user = self.repo.find_user(user_id)
        return f"{user.full_name} <{user.email}>" if user else None

    def welcome(self, user_id: int):
        return self.describe(user_id)


def top_level_report(service: UserService):
    return service.welcome(1)
