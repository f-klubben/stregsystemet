import random
import string
from datetime import timedelta

from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone

from stregsystem.models import Member, BaseModel


class MemberOTPRequest(BaseModel):
    OTP_DIGITS = 5

    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    code = models.CharField(max_length=OTP_DIGITS)  #  Only digits stored, but can start with multiple '0'
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    is_valid = models.BooleanField(default=True)

    class Meta:
        verbose_name = "OTP request"
        verbose_name_plural = "OTP requests"

    @classmethod
    def current_for(cls, member: Member):
        return cls.objects.filter(member=member, is_valid=True).order_by("-created_at").first()

    def is_unexpired(self, now=None) -> bool:
        now = now or timezone.now()
        return self.created_at >= now - timedelta(minutes=settings.SSO_CODE_DURATION_MIN)

    @classmethod
    def generate_otp_code(cls) -> str:
        return "".join(random.choices(string.digits, k=cls.OTP_DIGITS))
