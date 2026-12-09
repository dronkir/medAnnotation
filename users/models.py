from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):

    class Roles(models.TextChoices):
        ADMIN = "ADMIN", "Администратор"
        EXPERT = "EXPERT", "Эксперт"
        ANNOTATOR = "ANNOTATOR", "Разметчик"

    role = models.CharField(
        max_length=20,
        choices=Roles.choices,
        default=Roles.ANNOTATOR,
    )
