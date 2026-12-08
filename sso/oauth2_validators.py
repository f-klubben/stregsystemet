from oauth2_provider.oauth2_validators import OAuth2Validator


class StregsystemOAuth2Validator(OAuth2Validator):
    # Claims are only emitted when the mapped scope was granted.
    oidc_claim_scope = OAuth2Validator.oidc_claim_scope | {
        "groups": "groups",
        "username": "profile",
    }

    def is_pkce_required(self, client_id, request):
        """PKCE only protects public clients; server-side clients never send a code_challenge."""
        from oauth2_provider.models import get_application_model

        Application = get_application_model()
        application = Application.objects.filter(client_id=client_id).first()
        if application is None:
            return True
        return application.client_type == Application.CLIENT_PUBLIC

    def get_additional_claims(self):
        return {
            "groups": lambda request: list(request.user.groups.order_by("name").values_list("name", flat=True)),
            "username": lambda request: self._member_username(request.user),
            "name": lambda request: self._member_name(request.user),
        }

    def get_oidc_claims(self, token, token_handler, request):
        claims = super().get_oidc_claims(token, token_handler, request)
        return {claim: value for claim, value in claims.items() if value is not None}

    @staticmethod
    def _member(user):
        """The Member a companion user was created for, see Member.generate_companion_user."""
        if user is None or not user.is_authenticated:
            return None
        return user.member_set.order_by("pk").first()

    @classmethod
    def _member_username(cls, user):
        member = cls._member(user)
        return member.username if member is not None else None

    @classmethod
    def _member_name(cls, user):
        member = cls._member(user)
        if member is None:
            return None
        return f"{member.firstname} {member.lastname}".strip()
