import base64
import json
import os
from datetime import timedelta
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlparse

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import override_settings, TestCase
from django.urls import reverse
from django.utils import timezone
from django.conf import settings
from jwcrypto import jwk
from oauth2_provider.models import Application

from sso.auth_backends import PasswordlessMemberBackend
from sso.models import MemberOTPRequest
from sso.oauth2_validators import StregsystemOAuth2Validator
from stregsystem.models import Member, PendingSignup


class GenerateKeyCommandTests(TestCase):
    def test_generates_private_key(self):
        with TemporaryDirectory() as directory, override_settings(BASE_DIR=directory):
            call_command("generatekey")
            key_path = os.path.join(directory, "oidc.key")

            with open(key_path, "rb") as key_file:
                self.assertTrue(key_file.read().startswith(b"-----BEGIN PRIVATE KEY-----"))
            self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)


class BaseLoginTestCase(TestCase):
    def setUp(self):
        self.member = Member.objects.create(
            pk=1,
            username="jeff",
            firstname="jeff",
            lastname="jefferson",
            gender="M",
            email="jeff@example.com",
        )
        self.login_url = reverse("sso_login")

    def tearDown(self):
        MemberOTPRequest.objects.all().delete()

    def _post_stage1(self, username, next_url="/"):
        return self.client.post(
            self.login_url,
            {
                "stage": "1",
                "username": username,
                "next": next_url,
            },
        )

    def _post_stage2(self, username, otp, next_url="/"):
        return self.client.post(
            self.login_url,
            {
                "stage": "2",
                "username": username,
                "next": next_url,
                **{f"otp_{i+1}": d for i, d in enumerate(otp)},
            },
        )


class Stage1ViewTests(BaseLoginTestCase):

    def test_get_renders_stage1(self):
        response = self.client.get(self.login_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stage"], 1)

    def test_get_preserves_next_in_context(self):
        response = self.client.get(self.login_url + "?next=/dashboard/")
        self.assertEqual(response.context["next"], "/dashboard/")

    def test_empty_username_returns_error(self):
        response = self._post_stage1("")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stage"], 1)
        messages = [m.message for m in response.context["messages"]]
        self.assertTrue(any("brugernavn" in m.lower() for m in messages))

    def test_unknown_username_returns_error(self):
        response = self._post_stage1("ghost")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stage"], 1)
        messages = [m.message for m in response.context["messages"]]
        self.assertTrue(any("stregbruger" in m.lower() for m in messages))

    def test_known_username_advances_to_stage2(self):
        response = self._post_stage1("jeff")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stage"], 2)

    def test_known_username_creates_otp_request(self):
        self._post_stage1("jeff")
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member, is_valid=True).count(), 1)

    def test_repeated_stage1_reuses_existing_otp(self):
        self._post_stage1("jeff")
        self._post_stage1("jeff")
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member, is_valid=True).count(), 1)
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member, is_valid=False).count(), 0)

    def test_member_without_email_returns_error(self):
        self.member.email = ""
        self.member.save()
        response = self._post_stage1("jeff")
        self.assertEqual(response.context["stage"], 1)
        messages = [m.message for m in response.context["messages"]]
        self.assertTrue(any("mailadresse" in m.lower() for m in messages))

    def test_masked_email_in_context_on_stage2(self):
        response = self._post_stage1("jeff")
        self.assertIn("masked_email", response.context)
        self.assertNotIn("jeff@example.com", response.context["masked_email"])

    def test_unpaid_member_returns_error(self):
        self.member.signup_due_paid = False
        self.member.save()
        response = self._post_stage1("jeff")
        self.assertEqual(response.context["stage"], 1)
        messages = [m.message for m in response.context["messages"]]
        self.assertTrue(any("oprettelsesgebyr" in m.lower() for m in messages))
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member).count(), 0)

    def test_unapproved_member_returns_error(self):
        PendingSignup.objects.create(member=self.member)
        response = self._post_stage1("jeff")
        self.assertEqual(response.context["stage"], 1)
        messages = [m.message for m in response.context["messages"]]
        self.assertTrue(any("godkendt" in m.lower() for m in messages))
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member).count(), 0)


class Stage2ViewTests(BaseLoginTestCase):

    def setUp(self):
        super().setUp()
        # Put the member through stage 1 so a valid OTP exists
        self._post_stage1("jeff")
        self.otp = MemberOTPRequest.objects.get(member=self.member, is_valid=True).code

    def test_correct_otp_redirects(self):
        response = self._post_stage2("jeff", self.otp, next_url="/dashboard/")
        self.assertRedirects(response, "/dashboard/", fetch_redirect_response=False)

    def test_external_next_redirects_to_index(self):
        response = self._post_stage2("jeff", self.otp, next_url="https://example.com/phishing")
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_https_login_rejects_http_next(self):
        response = self.client.post(
            self.login_url,
            {
                "stage": "2",
                "username": "jeff",
                **{f"otp_{i+1}": d for i, d in enumerate(self.otp)},
                "next": "http://testserver/dashboard/",
            },
            secure=True,
        )
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_correct_otp_logs_user_in(self):
        self._post_stage2("jeff", self.otp)
        self.assertTrue(self.client.session.get("_auth_user_id"))

    def test_correct_otp_consumes_request(self):
        self._post_stage2("jeff", self.otp)
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member, is_valid=True).count(), 0)

    def test_wrong_otp_stays_on_stage2(self):
        response = self._post_stage2("jeff", "99999")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stage"], 2)

    def test_wrong_otp_does_not_log_in(self):
        self._post_stage2("jeff", "99999")
        self.assertFalse(self.client.session.get("_auth_user_id"))

    def test_wrong_otp_increments_failed_attempts(self):
        self._post_stage2("jeff", "99999")
        otp_req = MemberOTPRequest.objects.get(member=self.member, is_valid=True)
        self.assertEqual(otp_req.failed_attempts, 1)

    def test_max_attempts_issues_new_otp(self):
        for _ in range(settings.SSO_MAX_ATTEMPTS):
            self._post_stage2("jeff", "99999")
        # Original OTP should be invalidated; a fresh one issued
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member, is_valid=True).count(), 1)
        fresh = MemberOTPRequest.objects.get(member=self.member, is_valid=True)
        self.assertNotEqual(fresh.code, self.otp)

    def test_max_attempts_shows_resend_message(self):
        response = None
        for _ in range(settings.SSO_MAX_ATTEMPTS):
            response = self._post_stage2("jeff", "99999")
        messages = [m.message for m in response.context["messages"]]
        self.assertTrue(any("ny f-kode" in m.lower() for m in messages))

    def test_unknown_username_in_stage2_restarts(self):
        response = self._post_stage2("ghost", self.otp)
        self.assertRedirects(response, self.login_url, fetch_redirect_response=False)


class ResendOTPViewTests(BaseLoginTestCase):
    def setUp(self):
        super().setUp()
        self._post_stage1("jeff")
        self.original_otp = MemberOTPRequest.objects.get(member=self.member, is_valid=True).code
        self.resend_url = self.login_url

    def _resend(self, username="jeff", next_url="/"):
        MemberOTPRequest.objects.filter(member=self.member, is_valid=True).update(
            created_at=timezone.now() - timedelta(seconds=settings.SSO_RESEND_COOLDOWN_S)
        )
        return self.client.post(self.resend_url, {"stage": "1", "resend": "1", "username": username, "next": next_url})

    def test_resend_within_cooldown_reuses_otp(self):
        response = self.client.post(self.resend_url, {"stage": "1", "resend": "1", "username": "jeff", "next": "/"})
        self.assertEqual(response.context["stage"], 2)
        self.assertEqual(MemberOTPRequest.objects.get(member=self.member, is_valid=True).code, self.original_otp)
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member).count(), 1)

    def test_resend_invalidates_old_otp(self):
        self._resend()
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member, is_valid=True).count(), 1)
        self.assertEqual(MemberOTPRequest.objects.filter(code=self.original_otp, is_valid=True).count(), 0)

    def test_resend_creates_new_otp(self):
        self._resend()
        new_otp = MemberOTPRequest.objects.get(member=self.member, is_valid=True).code
        self.assertNotEqual(new_otp, self.original_otp)

    def test_resend_returns_stage2(self):
        response = self._resend()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stage"], 2)

    def test_resend_unknown_username_shows_error(self):
        response = self._resend(username="ghost")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stage"], 1)
        messages = [m.message for m in response.context["messages"]]
        self.assertTrue(any("stregbruger" in m.lower() for m in messages))

    def test_new_otp_is_accepted_after_resend(self):
        self._resend()
        new_otp = MemberOTPRequest.objects.get(member=self.member, is_valid=True).code
        response = self._post_stage2("jeff", new_otp)
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_old_otp_rejected_after_resend(self):
        self._resend()
        response = self._post_stage2("jeff", self.original_otp)
        self.assertFalse(self.client.session.get("_auth_user_id"))


class PasswordlessMemberBackendTests(BaseLoginTestCase):
    """
    Tests for the auth backend in isolation, called directly rather than
    through the view, to verify its contract independently.
    """

    def setUp(self):
        super().setUp()
        self.backend = PasswordlessMemberBackend()

    def _authenticate(self, username, otp):
        return self.backend.authenticate(None, username=username, otp=otp)

    def test_generate_companion_user_twice(self):
        self.member.generate_companion_user()

        self.member.paired_user = None
        self.member.generate_companion_user()

    def test_generated_companion_user_unique(self):
        self.member.generate_companion_user()
        new_user = self.member.paired_user

        self.member.paired_user = None
        self.member.save()
        self.member.generate_companion_user()

        # Check that the newly generated user actually is new.
        self.assertNotEquals(self.member.paired_user, new_user)

    def test_correct_otp_returns_user(self):
        MemberOTPRequest.objects.create(member=self.member, code="12345")
        user = self._authenticate("jeff", "12345")
        self.assertIsNotNone(user)

    def test_wrong_otp_returns_none(self):
        MemberOTPRequest.objects.create(member=self.member, code="12345")
        user = self._authenticate("jeff", "99999")
        self.assertIsNone(user)

    def test_no_otp_request_returns_none(self):
        user = self._authenticate("jeff", "12345")
        self.assertIsNone(user)

    def test_invalid_otp_request_returns_none(self):
        MemberOTPRequest.objects.create(member=self.member, code="12345", is_valid=False)
        user = self._authenticate("jeff", "12345")
        self.assertIsNone(user)

    def test_unknown_username_returns_none(self):
        user = self._authenticate("ghost", "12345")
        self.assertIsNone(user)

    def test_correct_otp_consumes_request(self):
        MemberOTPRequest.objects.create(member=self.member, code="12345")
        self._authenticate("jeff", "12345")
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member, is_valid=True).count(), 0)

    def test_wrong_otp_increments_failed_attempts(self):
        req = MemberOTPRequest.objects.create(member=self.member, code="12345")
        self._authenticate("jeff", "99999")
        req.refresh_from_db()
        self.assertEqual(req.failed_attempts, 1)

    def test_exceeded_attempts_returns_none_for_correct_otp(self):
        req = MemberOTPRequest.objects.create(
            member=self.member,
            code="12345",
            failed_attempts=settings.SSO_MAX_ATTEMPTS,
        )
        user = self._authenticate("jeff", "12345")
        self.assertIsNone(user)

    def test_within_attempt_limit_accepts_correct_otp(self):
        # MAX - 1 failures should still allow the correct code through
        req = MemberOTPRequest.objects.create(
            member=self.member,
            code="12345",
            failed_attempts=settings.SSO_MAX_ATTEMPTS - 1,
        )
        user = self._authenticate("jeff", "12345")
        self.assertIsNotNone(user)

    def test_missing_username_returns_none(self):
        user = self.backend.authenticate(None, username=None, otp="12345")
        self.assertIsNone(user)

    def test_missing_otp_returns_none(self):
        user = self.backend.authenticate(None, username="jeff", otp=None)
        self.assertIsNone(user)

    def test_get_user_returns_paired_user(self):
        MemberOTPRequest.objects.create(member=self.member, code="12345")
        user = self._authenticate("jeff", "12345")
        fetched = self.backend.get_user(user.pk)
        self.assertEqual(fetched, user)

    def test_get_user_rejects_inactive_user(self):
        self.member.generate_companion_user()
        user = self.member.paired_user
        user.is_active = False
        user.save()

        self.assertIsNone(self.backend.get_user(user.pk))

    def test_get_user_missing_returns_none(self):
        result = self.backend.get_user(99999)
        self.assertIsNone(result)


class GroupsClaimTests(TestCase):
    def setUp(self):
        User.objects.create(username="unrelated_user")
        self.member = Member.objects.create(username="jeff", firstname="jeff", lastname="jefferson", gender="M")
        self.member.generate_companion_user()
        self.user = self.member.paired_user
        self.user.groups.add(Group.objects.create(name="treo"), Group.objects.create(name="fit"))

    def _claims(self, scopes):
        request = SimpleNamespace(user=self.user, scopes=scopes)
        return StregsystemOAuth2Validator().get_oidc_claims(None, None, request)

    def test_groups_claim_with_scope(self):
        claims = self._claims(["openid", "groups"])
        self.assertEqual(claims["sub"], str(self.member.pk))
        self.assertEqual(claims["groups"], ["fit", "treo"])

    def test_groups_claim_requires_scope(self):
        self.assertNotIn("groups", self._claims(["openid"]))

    def test_groups_in_discovery_document(self):
        provider_settings = {**settings.OAUTH2_PROVIDER, "OIDC_ENABLED": True}
        with self.settings(OAUTH2_PROVIDER=provider_settings):
            response = self.client.get(reverse("oauth2_provider:oidc-connect-discovery-info"))
        self.assertIn("groups", response.json()["claims_supported"])
        self.assertIn("groups", response.json()["scopes_supported"])

    def test_well_known_redirects_to_provider_document(self):
        response = self.client.get("/.well-known/openid-configuration")
        self.assertRedirects(response, "/o/.well-known/openid-configuration", fetch_redirect_response=False)

    def test_discovery_route_does_not_match_suffixes(self):
        response = self.client.get("/.well-known/openid-configuration-extra")
        self.assertEqual(response.status_code, 404)


class MemberIdentityClaimTests(TestCase):
    """Clients map the SSO identity to their own users, so they need the stregusername."""

    def setUp(self):
        self.member = Member.objects.create(username="jeff", firstname="jeff", lastname="jefferson", gender="M")
        self.member.generate_companion_user()
        self.user = self.member.paired_user

    def _claims(self, user, scopes):
        request = SimpleNamespace(user=user, scopes=scopes)
        return StregsystemOAuth2Validator().get_oidc_claims(None, None, request)

    def test_member_claims_with_profile_scope(self):
        claims = self._claims(self.user, ["openid", "profile"])
        self.assertEqual(claims["username"], "jeff")
        self.assertEqual(claims["name"], "jeff jefferson")

    def test_member_claims_require_profile_scope(self):
        claims = self._claims(self.user, ["openid"])
        self.assertNotIn("username", claims)
        self.assertNotIn("name", claims)

    def test_member_claims_for_user_without_a_member(self):
        stranger = User.objects.create_user(username="stranger", password="unused")
        claims = self._claims(stranger, ["openid", "profile"])
        self.assertNotIn("username", claims)
        self.assertNotIn("name", claims)

    def test_member_claims_in_discovery_document(self):
        provider_settings = {**settings.OAUTH2_PROVIDER, "OIDC_ENABLED": True}
        with self.settings(OAUTH2_PROVIDER=provider_settings):
            response = self.client.get(reverse("oauth2_provider:oidc-connect-discovery-info"))
        self.assertIn("username", response.json()["claims_supported"])
        self.assertIn("name", response.json()["claims_supported"])


class ProfileScopeTests(TestCase):
    """Clients map the SSO identity to their own users, so the profile scope has to exist."""

    def test_profile_scope_is_offered(self):
        provider_settings = {**settings.OAUTH2_PROVIDER, "OIDC_ENABLED": True}
        with self.settings(OAUTH2_PROVIDER=provider_settings):
            response = self.client.get(reverse("oauth2_provider:oidc-connect-discovery-info"))
        self.assertIn("profile", response.json()["scopes_supported"])


class AdminLoginTests(TestCase):
    """Staff logins must keep working without a Member or SSO, and vice versa."""

    def setUp(self):
        self.admin_url = reverse("admin:index")

    def test_staff_user_without_member_can_log_in(self):
        User.objects.create_user(username="treo", password="secret", is_staff=True)
        response = self.client.post(
            reverse("admin:login"), {"username": "treo", "password": "secret", "next": self.admin_url}
        )
        self.assertRedirects(response, self.admin_url, fetch_redirect_response=False)

    def test_companion_user_has_no_admin_access(self):
        member = Member.objects.create(username="jeff", email="jeff@example.com")
        member.generate_companion_user()
        self.client.force_login(member.paired_user)
        self.assertEqual(self.client.get(self.admin_url).status_code, 302)


class SessionWithoutMemberTests(TestCase):
    """A Django session with no Member behind it must not become an SSO identity."""

    def setUp(self):
        self.application = Application.objects.create(
            name="client",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="http://localhost/cb",
            client_secret="secret",
        )
        self.staff = User.objects.create_user(username="treo", password="secret", is_staff=True)

    def _authorize_url(self):
        return (
            f"{reverse('authorize')}?client_id={self.application.client_id}"
            "&response_type=code&scope=openid&redirect_uri=http://localhost/cb&state=abc"
        )

    def _messages(self, url=reverse("sso_login")):
        response = self.client.get(url)
        return [m.message for m in response.context["messages"]]

    def test_session_without_member_is_sent_to_the_ffo_login(self):
        self.client.force_login(self.staff)

        response = self.client.get(self._authorize_url())

        self.assertTrue(response["Location"].startswith("/ffo/login/?next="))

    def test_denied_session_is_not_logged_out(self):
        self.client.force_login(self.staff)
        self.client.get(self._authorize_url())

        self.assertEqual(int(self.client.session["_auth_user_id"]), self.staff.pk)

    def test_ffo_login_explains_the_missing_member_link(self):
        self.client.force_login(self.staff)

        messages = self._messages()

        self.assertTrue(any("koblet til en stregbruger" in message for message in messages))
        self.assertFalse(any("fortsætte" in message for message in messages))

    def test_member_with_pending_signup_is_sent_to_the_ffo_login(self):
        member = Member.objects.create(username="jeff", email="jeff@example.com")
        PendingSignup.objects.create(member=member)
        member.generate_companion_user()
        self.client.force_login(member.paired_user)

        response = self.client.get(self._authorize_url())

        self.assertTrue(response["Location"].startswith("/ffo/login/?next="))

    def test_ffo_login_explains_the_pending_signup(self):
        member = Member.objects.create(username="jeff", email="jeff@example.com")
        PendingSignup.objects.create(member=member)
        member.generate_companion_user()
        self.client.force_login(member.paired_user)

        messages = self._messages()

        self.assertTrue(any("godkendt" in message for message in messages))

    def test_eligible_member_reaches_consent(self):
        member = Member.objects.create(username="jeff", email="jeff@example.com")
        member.generate_companion_user()
        self.client.force_login(member.paired_user)

        response = self.client.get(self._authorize_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="allow"')


class AuthorizeViewTests(TestCase):
    """Authorization requests must land on the FFO login, not the admin login."""

    def setUp(self):
        self.application = Application.objects.create(
            name="client",
            client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="http://localhost/cb",
        )

    def _authorize_url(self):
        return (
            f"{reverse('authorize')}?client_id={self.application.client_id}"
            "&response_type=code&scope=openid&redirect_uri=http://localhost/cb&state=abc"
        )

    def test_anonymous_authorize_redirects_to_ffo_login(self):
        response = self.client.get(self._authorize_url())
        self.assertTrue(response["Location"].startswith("/ffo/login/?next="))

    def test_pkce_required_for_public_clients_only(self):
        confidential = Application.objects.create(
            name="server",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="http://localhost/cb",
        )
        validator = StregsystemOAuth2Validator()

        self.assertTrue(validator.is_pkce_required(self.application.client_id, None))
        self.assertFalse(validator.is_pkce_required(confidential.client_id, None))


class InactiveMemberLoginTests(BaseLoginTestCase):
    def test_inactive_member_cannot_request_an_otp(self):
        self.member.active = False
        self.member.save()
        response = self._post_stage1("jeff")
        self.assertEqual(response.context["stage"], 1)
        messages = [m.message for m in response.context["messages"]]
        self.assertTrue(any("ikke længere aktiv" in m for m in messages))
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member).count(), 0)


class UnknownStageTests(BaseLoginTestCase):
    def test_non_numeric_stage_restarts_the_login(self):
        response = self.client.post(self.login_url, {"stage": "abc", "username": "jeff"})
        self.assertRedirects(response, self.login_url, fetch_redirect_response=False)
        self.assertEqual(MemberOTPRequest.objects.filter(member=self.member).count(), 0)


class ScopeTests(TestCase):
    def test_only_the_documented_scopes_are_advertised(self):
        provider_settings = {**settings.OAUTH2_PROVIDER, "OIDC_ENABLED": True}
        with self.settings(OAUTH2_PROVIDER=provider_settings):
            response = self.client.get(reverse("oauth2_provider:oidc-connect-discovery-info"))
        self.assertEqual(
            set(response.json()["scopes_supported"]),
            {"openid", "profile", "groups", "group_members", "sales", "perform_sale"},
        )


class ManagementUrlTests(TestCase):
    """The client and token management views belong in the admin, not in the provider."""

    def test_management_views_are_not_routed(self):
        for url in ("/o/applications/", "/o/applications/register/", "/o/authorized_tokens/"):
            self.assertEqual(self.client.get(url).status_code, 404, url)


class OIDCEnabledTestCase(TestCase):
    """Turns OIDC on with a throwaway signing key for the duration of the class."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        key = jwk.JWK.generate(kty="RSA", size=2048)
        cls.oidc_settings = override_settings(
            OAUTH2_PROVIDER={
                **settings.OAUTH2_PROVIDER,
                "OIDC_ENABLED": True,
                "OIDC_RSA_PRIVATE_KEY": key.export_to_pem(private_key=True, password=None).decode(),
                # The server class is cached per view class, so rebuild it per request.
                "ALWAYS_RELOAD_OAUTHLIB_CORE": True,
            }
        )
        cls.oidc_settings.enable()

    @classmethod
    def tearDownClass(cls):
        cls.oidc_settings.disable()
        super().tearDownClass()


class ClientCredentialsScopeTests(OIDCEnabledTestCase):
    def setUp(self):
        self.application = Application.objects.create(
            name="machine",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_CLIENT_CREDENTIALS,
            client_secret="secret",
            algorithm=Application.RS256_ALGORITHM,
        )

    def _token(self, scope):
        return self.client.post(
            reverse("oauth2_provider:token"),
            {
                "grant_type": "client_credentials",
                "client_id": self.application.client_id,
                "client_secret": "secret",
                "scope": scope,
            },
        )

    def test_identity_scopes_are_rejected(self):
        for scope in ("openid", "profile", "groups", "openid profile groups"):
            response = self._token(scope)
            self.assertEqual(response.status_code, 400, scope)
            self.assertEqual(response.json()["error"], "invalid_scope", scope)

    def test_api_scopes_are_granted(self):
        response = self._token("perform_sale")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["scope"], "perform_sale")

    def test_api_scope_token_passes_bearer_validation(self):
        access_token = self._token("perform_sale").json()["access_token"]
        validator = StregsystemOAuth2Validator()
        self.assertTrue(validator.validate_bearer_token(access_token, ["perform_sale"], SimpleNamespace()))

    def test_userinfo_rejects_a_token_without_a_member(self):
        access_token = self._token("perform_sale").json()["access_token"]
        response = self.client.get(reverse("oauth2_provider:user-info"), HTTP_AUTHORIZATION=f"Bearer {access_token}")
        self.assertEqual(response.status_code, 401)


class GroupMembersEndpointTests(OIDCEnabledTestCase):
    def setUp(self):
        User.objects.create(username="unrelated_user")
        self.application = Application.objects.create(
            name="syncer",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_CLIENT_CREDENTIALS,
            client_secret="secret",
            algorithm=Application.RS256_ALGORITHM,
        )
        self.member = Member.objects.create(
            username="jeff", firstname="jeff", lastname="jefferson", gender="M", email="jeff@example.com"
        )
        self.member.generate_companion_user()
        self.member.paired_user.groups.add(Group.objects.create(name="treo"))
        Group.objects.create(name="idle")

    def _get(self, scope="group_members"):
        token = self.client.post(
            reverse("oauth2_provider:token"),
            {
                "grant_type": "client_credentials",
                "client_id": self.application.client_id,
                "client_secret": "secret",
                "scope": scope,
            },
        ).json()["access_token"]
        return self.client.get(reverse("api_group_members"), HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_lists_members_under_their_groups(self):
        self.assertEqual(self._get().json(), {"idle": [], "treo": [self.member.pk]})

    def test_leaves_out_members_who_cannot_log_in(self):
        self.member.active = False
        self.member.save()

        self.assertEqual(self._get().json(), {"idle": [], "treo": []})

    def test_requires_a_token(self):
        self.assertEqual(self.client.get(reverse("api_group_members")).status_code, 401)

    def test_requires_the_scope(self):
        self.assertEqual(self._get("perform_sale").status_code, 403)


def _jwt_claims(id_token):
    payload = id_token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


class ProviderFlowTestCase(OIDCEnabledTestCase):
    """Drives the real authorize -> login -> consent -> token exchange."""

    def setUp(self):
        User.objects.create(username="unrelated_user")
        self.member = Member.objects.create(
            username="jeff", firstname="jeff", lastname="jefferson", gender="M", email="jeff@example.com"
        )
        self.member.generate_companion_user()
        self.user = self.member.paired_user
        self.application = Application.objects.create(
            name="Test client",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="http://localhost/cb",
            client_secret="secret",
            algorithm=Application.RS256_ALGORITHM,
        )

    def _authorize_url(self, scope="openid profile groups"):
        return (
            f"{reverse('authorize')}?client_id={self.application.client_id}"
            f"&response_type=code&scope={quote(scope)}&redirect_uri=http://localhost/cb&state=abc"
        )

    def _login(self, next_url):
        self.client.post(reverse("sso_login"), {"stage": "1", "username": "jeff", "next": next_url})
        otp = MemberOTPRequest.objects.get(member=self.member, is_valid=True).code
        response = self.client.post(
            reverse("sso_login"),
            {
                "stage": "2",
                "username": "jeff",
                "next": next_url,
                **{f"otp_{i+1}": d for i, d in enumerate(otp)},
            },
        )
        self.assertEqual(response.status_code, 302, response)

    def _mint(self, scope="openid profile groups"):
        url = self._authorize_url(scope)
        self._login(url)
        granted = self.client.post(
            url,
            {
                "client_id": self.application.client_id,
                "redirect_uri": "http://localhost/cb",
                "response_type": "code",
                "state": "abc",
                "scope": scope,
                "allow": "Authorize",
            },
        )
        code = parse_qs(urlparse(granted["Location"]).query)["code"][0]
        response = self.client.post(
            reverse("oauth2_provider:token"),
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "http://localhost/cb",
                "client_id": self.application.client_id,
                "client_secret": "secret",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _refresh(self, refresh_token):
        return self.client.post(
            reverse("oauth2_provider:token"),
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.application.client_id,
                "client_secret": "secret",
            },
        )

    def _deactivate_user(self):
        user = User.objects.get(pk=self.user.pk)
        user.is_active = False
        user.save()


class ProviderFlowTests(ProviderFlowTestCase):
    def test_mints_an_id_token_for_the_member(self):
        claims = _jwt_claims(self._mint()["id_token"])
        self.assertEqual(claims["sub"], str(self.member.pk))
        self.assertEqual(claims["username"], "jeff")
        self.assertEqual(claims["name"], "jeff jefferson")

    def test_groups_claim_reaches_the_id_token(self):
        self.user.groups.add(Group.objects.create(name="treo"))
        self.assertEqual(_jwt_claims(self._mint()["id_token"])["groups"], ["treo"])

    def test_service_scope_is_not_grantable_through_a_login(self):
        url = self._authorize_url("openid group_members")
        self._login(url)

        response = self.client.get(url)

        self.assertEqual(parse_qs(urlparse(response["Location"]).query)["error"], ["invalid_scope"])

    def test_access_token_answers_userinfo(self):
        access_token = self._mint()["access_token"]
        response = self.client.get(reverse("oauth2_provider:user-info"), HTTP_AUTHORIZATION=f"Bearer {access_token}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["username"], "jeff")

    def test_refresh_grant_issues_a_new_access_token(self):
        tokens = self._mint()
        response = self._refresh(tokens["refresh_token"])
        self.assertEqual(response.status_code, 200)
        self.assertIn("access_token", response.json())


class TokenEligibilityTests(ProviderFlowTestCase):
    def test_inactive_member_cannot_authorize(self):
        self.member.active = False
        self.member.save()
        self.client.force_login(self.user)
        response = self.client.get(self._authorize_url())
        self.assertTrue(response["Location"].startswith("/ffo/login/?next="))

    def test_deactivated_user_cannot_refresh(self):
        tokens = self._mint()
        self._deactivate_user()
        response = self._refresh(tokens["refresh_token"])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_member_losing_eligibility_cannot_refresh(self):
        tokens = self._mint()
        self.member.signup_due_paid = False
        self.member.save()
        response = self._refresh(tokens["refresh_token"])
        self.assertEqual(response.status_code, 400)

    def test_deactivated_user_access_token_is_rejected(self):
        tokens = self._mint()
        self._deactivate_user()
        response = self.client.get(
            reverse("oauth2_provider:user-info"), HTTP_AUTHORIZATION=f"Bearer {tokens['access_token']}"
        )
        self.assertEqual(response.status_code, 401)

    def test_deactivated_member_api_token_is_rejected(self):
        access_token = self._mint("perform_sale")["access_token"]
        self._deactivate_user()
        validator = StregsystemOAuth2Validator()
        self.assertFalse(validator.validate_bearer_token(access_token, ["perform_sale"], SimpleNamespace()))
