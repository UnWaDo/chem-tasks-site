import secrets

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.db.models.functions import Lower

from .site_info import ABOUT, POLICY


def random_nickname():
    return f"Химик-{secrets.token_hex(5)}"


class StudentGroup(models.Model):
    name = models.CharField("название", max_length=100, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "класс"
        verbose_name_plural = "классы"

    def __str__(self):
        return self.name


class Student(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="student")
    group = models.ForeignKey(StudentGroup, on_delete=models.CASCADE, related_name="students", verbose_name="класс")
    full_name = models.CharField("ФИО", max_length=200)
    nickname = models.CharField("псевдоним", max_length=32, default=random_nickname, validators=[
        RegexValidator(r"\A[\w -]+\Z", "Используйте буквы, цифры, пробел, дефис или подчёркивание."),
    ])
    nickname_locked = models.BooleanField("запретить смену псевдонима", default=False)

    class Meta:
        ordering = ["full_name"]
        constraints = [models.UniqueConstraint(
            Lower("nickname"), "group", name="student_group_nickname_unique",
            violation_error_message="Такой псевдоним уже есть в классе.",
        )]
        verbose_name = "ученик"
        verbose_name_plural = "ученики"

    def __str__(self):
        return self.full_name


class SiteInfo(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    about = models.TextField("о сайте", default=ABOUT)
    operator = models.CharField("ответственный за сайт", max_length=200, default="Мезенцев Игорь Александрович")
    email = models.EmailField("электронная почта", default="mezentsev.igor@gmail.com")
    contact_url = models.URLField("дополнительная ссылка для связи", blank=True, default="https://t.me/unwado")
    policy = models.TextField("политика сайта", default=POLICY)

    class Meta:
        verbose_name = verbose_name_plural = "сведения о сайте"
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name="single_site_info")]

    def __str__(self):
        return "Сведения о сайте"
