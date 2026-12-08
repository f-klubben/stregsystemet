# Stregsystem SSO

Authenticate Members through proof-of-email via One-time password / Magic-link.

## Why?

This provides a unified login experience for our Members and Volunteers across services,
similar to how the tech giants do it (FFAANG: F-club, Facebook ... etc.).

- Enables unrestricted publicly facing services without eroding Member-trust
- Allows access to API endpoints outside whitelisted IP-ranges (AAU network)
- Looks cool, and makes Members feel something familiar

## Scopes
Scopes limit what a client may do. They are permissions requested by the
client, not claims returned in the ID token. Every API scope must be enforced
by its corresponding endpoint before that endpoint is considered protected.

- `openid`: Required for OpenID Connect (ID token / userinfo).
- `profile`: Adds the member's `username` and `name` claims.
- `groups`: Adds a `groups` claim listing the names of the member's groups.
- `member:balance`: Access to the member balance endpoint.
- `member:active`: Access to the member active-status endpoint.
- `member:sales`: Access to the member sales endpoint.
- `member:id`: Access to the member ID endpoint.
- `member:email`: Access to the member e-mail endpoint.
- `member:name`: Access to the member first- and last name endpoint.
- `member:year`: Access to the member enrollment-year endpoint.
- `member:gender`: Access to the member gender endpoint.

At present, `openid`, `profile` and `groups` are implemented; a client that needs
to identify the member must request `openid profile`. The `member:*` scopes are
reserved for the corresponding APIs and must not be presented as protecting those
APIs until token and scope checks are added.

## How to set up

In production, set `ISS_ENDPOINT` in the `[oidc]` section of `local.cfg` to the
public HTTPS origin, for example `https://stregsystem.fklub.dk`; it is what the
ID tokens carry as `iss`. Provide the signing key in `OIDC_RSA_PRIVATE_KEY`, or
point `OIDC_RSA_PRIVATE_KEY_FILE` at a key file. For local development, `oidc.key`
in the project root is used when neither is set. Generate it with
`python manage.py generatekey`. Without a key, the project still runs, but its
OpenID Connect endpoints are disabled.

### 1. Figure out grant type (authorization flow) for your need

More info on grant types: https://oauth.net/2/grant-types/

**Authorization code** - public vs. confidential app: Public = You cannot hide source code (e.g. API-keys).
For public PKCE is necessary.

**Client credentials**: Used for machine-to-machine interaction, typically not concerning users.
These are traditional API-keys as you know them, they are granted directly by us, and are not granted by users.
Not related to SSO.

If you decide on authorization code or device authorization, then this guide is still for you.

### 2. Insert SSO button in your app
If you're using something other than HTML/CSS, then you'll need to recreate the buttons manually.

Take the button markup and stylesheet from the F-klub design kit:
<https://github.com/f-klubben/logo/tree/master/components/sso-buttons>. The kit owns the
component, this document owns the flow. Both buttons start the same `openid profile groups` flow; the
outline variant is only an alternative label for sites that present a volunteer/admin entry
point, and the service must decide access from the returned `groups` claim.

### 3. Implement callback in your app

Your app is going to need a landing page to redirect to after the user authorizes the scopes.

### 4. Get API credentials

Contact fit[at]fklub.dk to register an application, then we'll provide `client_id`, `client_secret`, etc.,
and configure redirect URLs and more.

### ?. Profit ???
Now *our* users will be able to use your service, thank you!
