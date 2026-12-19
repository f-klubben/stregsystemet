import random
import string

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.db import models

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

    @staticmethod
    def current_for(member: Member):
        return MemberOTPRequest.objects.filter(member=member, is_valid=True).order_by("-created_at").first()

    @classmethod
    def generate_otp_code(cls) -> str:
        return "".join(random.choices(string.digits, k=cls.OTP_DIGITS))
