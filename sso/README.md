# Stregsystem SSO

Authenticate Members through proof-of-email via One-time password / Magic-link.

## Why?

This provides a unified login experience for our Members and Volunteers across services.

- Enables unrestricted publicly facing services without eroding Member-trust
- Allows access to API endpoints outside whitelisted IP-ranges (AAU network)
- F-Klub brand

## Scopes
Scopes limit what a client may do. They are permissions requested by the client, not claims returned in the ID token. Every API scope must be enforced by its corresponding endpoint before that endpoint is considered protected.

- `openid`: Required for OpenID Connect (ID token / userinfo).
- `profile`: Adds the member's `username` and `name` claims.
- `groups`: Adds a `groups` claim listing the names of the member's groups.
- `group_members`: Lists every member's group memberships. Only a client-credentials client can hold it.
- `sales`: Access to the member's sale history.
- `perform_sale`: Perform sales on behalf of the member.
- `otp`: Retrieve the member's current OTP code.

The identity scopes need a member, so they are only granted to the authorization-code flow; a client-credentials client cannot request them.

## Admin login

The admin panel has a separate password login, but they share the same session cookie, so you can only ever log into one at a time.

| Configuration | `/admin/login/` | FFO login | OAuth authorize | `/admin/` after FFO session |
|---|---|---|---|---|
| Staff `User`, no `paired_user` | Works | Rejected: no `Member` with that username | Redirected to FFO login, which explains there is no linked stregbruger; the admin session stays logged in | — (use the password login) |
| Member with a generated companion `User` | Unusable password | Works | Works | Redirected to the admin login; companion users are never staff |
| Staff `User` set as a Member's `paired_user` | Works (password login) | Works and returns that staff `User` | Works | Granted: the F-code login is an admin session. Do not pair staff users to Members in the admin |
| Member blocked by `sso_blocker` (inactive, no email, unpaid, unapproved) | Unrelated | Refused with the reason | Redirected to FFO login with the reason | No SSO session |

Companion users are created with `is_staff=False` and an unusable password. The member's `paired_user` is editable under the cautionary fieldset in the Member admin.

## How to set up

In production, set `ISS_ENDPOINT` in the `[oidc]` section of `local.cfg` to the public HTTPS origin, for example `https://stregsystem.fklub.dk`, it is what the ID tokens carry as `iss`;
with a signing key configured, production refuses to start without it. In debug it defaults to `http://localhost:8000`. Provide the signing key in `OIDC_RSA_PRIVATE_KEY`, or point `OIDC_RSA_PRIVATE_KEY_FILE` at a key file.
For local development, `oidc.key` in the project root is used when neither is set. Generate it with `python manage.py generatekey`. Without a key, the project still runs, but its OpenID Connect endpoints are disabled.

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
<https://github.com/f-klubben/logo/tree/master/components/sso-buttons>.
Both buttons start the same `openid profile groups` flow.
The outline variant is only an alternative label for sites that present a volunteer/admin entry point, and the service must decide access from the returned `groups` claim.

### 3. Implement callback in your app

Your app is going to need a landing page to redirect to after the user authorizes the scopes.

### 4. Get API credentials

Contact fit[at]fklub.dk to register an application, then we'll provide `client_id`, `client_secret`, etc., and configure redirect URLs and more.

### ?. Profit ???
Now *our* users will be able to use your service, thank you!
