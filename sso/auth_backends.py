import hmac
from datetime import timedelta
from typing import Optional

from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone

from sso.models import MemberOTPRequest
from stregsystem.models import Member
from django.conf import settings


class PasswordlessMemberBackend:
    """
    Minimal passwordless authentication backend.
    """

    def authenticate(
        self, request, username: Optional[str] = None, otp: Optional[str] = None, **kwargs: object
    ) -> Optional[User]:
        if not username or not otp:
            return None

        try:
            member = Member.objects.get(username=username)
        except Member.DoesNotExist:
            return None

        with transaction.atomic():
            otp_request = (
                MemberOTPRequest.objects.select_for_update()
                .filter(member=member, is_valid=True)
                .order_by("-created_at")
                .first()
            )
            if not otp_request:
                return None

            # Too old request
            if otp_request.created_at < timezone.now() - timedelta(minutes=settings.SSO_CODE_DURATION_MIN):
                otp_request.is_valid = False
                otp_request.save()
                return None

            # Too many tries for this OTP
            if otp_request.failed_attempts >= settings.SSO_MAX_ATTEMPTS:
                otp_request.is_valid = False
                otp_request.save()
                return None

            clean_otp = ''.join(c for c in otp if c.isdigit())

            if not clean_otp:
                return None

            # Test whether correct OTP provided
            if not hmac.compare_digest(otp_request.code, clean_otp):
                otp_request.failed_attempts += 1
                otp_request.save()
                return None

            # Login successful - Clear login attempts
            otp_request.is_valid = False
            otp_request.save()

        if member.paired_user is None:
            member.generate_companion_user()

        # ModelBackend behavior (user_can_authenticate checks is_active).
        if not member.paired_user.is_active:
            return None

        return member.paired_user

    def get_user(self, user_id) -> Optional[User]:
        return User.objects.filter(pk=user_id, is_active=True).first()


def sso_blocker(member: Member) -> Optional[str]:
    if not member.active:
        return "Din stregbruger er ikke længere aktiv. Kontakt TREO'en på treo@fklub.dk for hjælp"

    if not member.email:
        return "Din stregbruger har ingen mailadresse. Kontakt TREO'en på treo@fklub.dk for hjælp"

    if not member.signup_due_paid:
        return "Din stregbruger mangler at betale oprettelsesgebyret. Kontakt TREO'en på treo@fklub.dk for hjælp"

    if not member.signup_approved():
        return "Din stregbruger mangler at blive godkendt af TREO'en. Kontakt TREO'en på treo@fklub.dk for hjælp"

    return None


def user_sso_blocker(user) -> Optional[str]:
    if user is None or not user.is_authenticated:
        return None

    member = Member.from_user(user)
    if member is None:
        return "Din bruger er ikke koblet til en stregbruger. Kontakt TREO'en på treo@fklub.dk"

    return sso_blocker(member)
