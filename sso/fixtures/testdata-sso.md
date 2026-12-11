The [accompanying fixture](./testdata-sso.json) loads everything the SSO/OIDC provider needs, without touching existing members:

```sh
python manage.py loaddata sso/fixtures/testdata-sso.json
```

It is standalone. It needs no other fixture, but OIDC endpoints are only served once a signing key exists (`python manage.py generatekey`, or `OIDC_RSA_PRIVATE_KEY` / `OIDC_RSA_PRIVATE_KEY_FILE`).

## Members

| Username | Eligible | WHY? |
|---|---|---|
| `ada` | yes | Paid, approved, has a companion user in `treo` and `fit`, and active provider sessions |
| `bob` | yes | Has no companion user, so completing the OTP login creates `auth_702` (holds the valid OTP below) |
| `carol` | no | Has no email address |
| `dave` | no | Is deactivated (`active = false`) |
| `erin` | no | Has not paid the signup due |
| `frank` | no | Has an unapproved pending signup |
| `grace` | no | Is eligible, but her companion user is deactivated (`is_active = false`) |
| `heidi` | yes | Paid, approved, has a companion user in `fit` |

## OTP requests

| Member | Code | WHY? |
|---|---|---|
| `ada` | `F-12345` | Log in as an existing companion user |
| `bob` | `F-54321` | Log in and exercise companion-user creation |

`created_at` is stamped in the future, so the 15-minute freshness check never invalidates these requests. Loading the fixture therefore keeps both logins usable; a plain stage-1 login replaces them with a freshly mailed code (printed to the server output).

## OAuth applications

| Name | Client id | Secret | Type | Grant | Redirect URI | WHY? |
|---|---|---|---|---|---|---|
| Fappen | `fappen` | — | public | authorization-code | `http://localhost:3000/callback` | PKCE-required client for the full login flow (send an S256 `code_challenge`) |
| F-Klub-hjemmesiden | `hjemmeside` | `hemmelig` | confidential | authorization-code | `http://localhost:8000/oidc/callback` | Server-side client, no PKCE |
| Gruppe-synkronisering | `gruppesynk` | `servicehemmelig` | confidential | client-credentials | — | Machine-to-machine client for `/api/groups` |
| Legacy SSO | `legacy` | — | public | implicit | `http://localhost:3000/implicit` | Holds a session without a refresh token |

## Tokens

| Token | User | Application | Scope | WHY? |
|---|---|---|---|---|
| `fixture-access-fappen` | `ada` | Fappen | `openid profile groups` | The access token behind the revocable session |
| `fixture-refresh-fappen` | `ada` | Fappen | `openid profile groups` | Shows up as `refresh:701` on Ada's userinfo page |
| `fixture-access-implicit` | `ada` | Legacy SSO | `openid profile groups` | Shows up as `access:702` and is revoked as an access token |
| `fixture-access-groups` | — | Gruppe-synkronisering | `group_members` | Accepted by `/api/groups` |
| `fixture-access-sales` | — | Gruppe-synkronisering | `perform_sale` | Rejected by `/api/groups` with 403 |

The tokens expire in 2035, so they keep working after a reload.

```sh
curl -H "Authorization: Bearer fixture-access-groups" http://localhost:8000/api/groups
# {"fit": [701, 708], "treo": [701]}
```

Ada's sessions are listed (and can be revoked) at `/stregsystem/<room_id>/user/701/`, given a room from the database.

An ID token minted for `ada` through `fappen` carries `sub` `701`, `username` `ada`, `name` `Ada Lovelace` and `groups` `["fit", "treo"]`.
