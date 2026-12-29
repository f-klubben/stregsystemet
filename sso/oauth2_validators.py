from oauth2_provider.models import Application, get_application_model
from oauth2_provider.oauth2_validators import OAuth2Validator

from sso.auth_backends import user_sso_blocker
from stregsystem.models import Member


class StregsystemOAuth2Validator(OAuth2Validator):
    # Claims are only emitted when the mapped scope was granted.
    oidc_claim_scope = OAuth2Validator.oidc_claim_scope | {
        "groups": "groups",
        "username": "profile",
        "email": "email",
    }

    # These describe a member, so they only make sense for a client acting as one.
    IDENTITY_SCOPES = frozenset({"openid", "profile", "groups", "email"})

    # These describe the whole club, so they only make sense for a service.
    SERVICE_SCOPES = frozenset({"group_members"})

    def validate_scopes(self, client_id, scopes, client, request, *args, **kwargs):
        if not super().validate_scopes(client_id, scopes, client, request, *args, **kwargs):
            return False
        if request.grant_type == "client_credentials":
            return not self.IDENTITY_SCOPES.intersection(scopes)
        return not self.SERVICE_SCOPES.intersection(scopes)

    def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
        if not super().validate_refresh_token(refresh_token, client, request, *args, **kwargs):
            return False
        return self._member_may_use_sso(request.user)

    def validate_bearer_token(self, token, scopes, request):
        if not super().validate_bearer_token(token, scopes, request):
            return False
        if request.user is None:
            # A client-credentials token has no member, so it may only carry API scopes.
            return not self.IDENTITY_SCOPES.intersection(request.scopes)
        return self._member_may_use_sso(request.user)

    def is_pkce_required(self, client_id, request):
        """PKCE only protects public clients; server-side clients never send a code_challenge."""
        if not super().is_pkce_required(client_id, request):
            return False
        application = get_application_model().objects.filter(client_id=client_id).first()
        return application is None or application.client_type == Application.CLIENT_PUBLIC

    def get_additional_claims(self):
        return {
            "groups": lambda request: list(request.user.groups.order_by("name").values_list("name", flat=True)),
            "username": lambda request: self._member_username(request.user),
            "name": lambda request: self._member_name(request.user),
            "email": lambda request: self._member_email(request.user),
        }

    def get_oidc_claims(self, token, token_handler, request):
        claims = super().get_oidc_claims(token, token_handler, request)
        claims = {claim: value for claim, value in claims.items() if value is not None}
        member = Member.from_user(request.user)
        if "sub" in claims and member is not None:
            claims["sub"] = str(member.pk)
        return claims

    @classmethod
    def _member_username(cls, user):
        member = Member.from_user(user)
        return member.username if member is not None else None

    @classmethod
    def _member_email(cls, user):
        member = Member.from_user(user)
        return member.email if member is not None else None

    @classmethod
    def _member_name(cls, user):
        member = Member.from_user(user)
        if member is None:
            return None
        return f"{member.firstname} {member.lastname}".strip()

    @staticmethod
    def _member_may_use_sso(user) -> bool:
        return user.is_active and user.is_authenticated and user_sso_blocker(user) is None
