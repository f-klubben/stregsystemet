# SSO test data

Login at http://localhost:8000/ffo/login/ (`ada`: `F-12345`, `bob`: `F-54321`; other members: see table below).

```sh
python manage.py loaddata sso/fixtures/testdata-sso.json
python manage.py generatekey
```

Fixed PKs 701-708: loading overwrites any existing `auth_user`, `auth_group`, `stregsystem_member`, `stregsystem_pendingsignup`, `sso_memberotprequest` and `oauth2_provider_*` rows with those PKs. Group names `treo` and `fit` must not already exist.

## Members

| PK | Username | Stage 1 | Login | Data |
|---|---|---|---|---|
| 701 | `ada` | pass | yes | `signup_due_paid`, approved, companion user 701 (`treo`, `fit`), OTP row, tokens |
| 702 | `bob` | pass | yes | companion user created on first login; OTP row |
| 703 | `carol` | rejected | — | no email |
| 704 | `dave` | rejected | — | `active = false` |
| 705 | `erin` | rejected | — | `signup_due_paid = false` |
| 706 | `frank` | rejected | — | `PendingSignup` 701, status `U` |
| 707 | `grace` | code mailed | no | companion user 707 is `is_active = false` |
| 708 | `heidi` | code mailed | yes | companion user 708 (`fit`); no OTP row, code is mailed |

`carol`/`dave`/`erin`/`frank` get an error message on stage 1. `grace`/`heidi` get a fresh random code printed to server output (no fixture OTP row).

## Companion users (`auth_user`)

| PK | Username | Active | Groups | Member |
|---|---|---|---|---|
| 701 | `ada` | yes | `treo`, `fit` | 701 |
| 707 | `grace` | no | `treo` | 707 |
| 708 | `heidi` | yes | `fit` | 708 |

`bob` has none; first successful OTP login creates one with the next free PK.

## OTP requests

| PK | Member | Code | `created_at` |
|---|---|---|---|
| 701 | `ada` | `12345` | `2035-01-01T00:00:00Z` |
| 702 | `bob` | `54321` | `2035-01-01T00:00:00Z` |

Entered as `F-12345` / `F-54321` (UI prefix `F` is fixed; stored code is 5 digits). Stage 1 reuses these rows without mailing, so the codes work as loaded. Each login sets `is_valid = false`; reload the fixture to reuse. The 2035 timestamp keeps them unexpired; the form countdown shows the remaining time to 2035.

## OAuth applications

| PK | Client id | Secret | Type | Grant | Redirect URI |
|---|---|---|---|---|---|
| 701 | `fappen` | — | public | authorization-code | `http://localhost:3000/callback` |
| 702 | `hjemmeside` | `hemmelig` | confidential | authorization-code | `http://localhost:8000/oidc/callback` |
| 703 | `gruppesynk` | `servicehemmelig` | confidential | client-credentials | — |
| 704 | `legacy` | — | public | implicit | `http://localhost:3000/implicit` |

`fappen` requires PKCE (S256 `code_challenge`); `hjemmeside` does not.

## Tokens

All expire `2035-01-01T00:00:00Z`.

| PK | Kind | Token | User | Application | Scope |
|---|---|---|---|---|---|
| 701 | access | `fixture-access-fappen` | `ada` | `fappen` | `openid profile groups` |
| 702 | access | `fixture-access-implicit` | `ada` | `legacy` | `openid profile groups` |
| 703 | access | `fixture-access-groups` | — | `gruppesynk` | `group_members` |
| 704 | access | `fixture-access-sales` | — | `gruppesynk` | `perform_sale` |
| 701 | refresh | `fixture-refresh-fappen` | `ada` | `fappen` | access token 701 |

Revoked sessions on `menu_userinfo`: refresh 701 (`refresh:701`), access 702 (`access:702`, no refresh token). Refresh 701 has `access_token = 701`, so revoking it leaves access token 701 valid until expiry.

## Commands

```sh
curl -H "Authorization: Bearer fixture-access-groups" http://localhost:8000/api/admin/groups
# {"fit": [701, 708], "treo": [701]}

curl -i -H "Authorization: Bearer fixture-access-sales" http://localhost:8000/api/admin/groups
# 403 (access token scope is perform_sale, not group_members)

curl -i -H "Authorization: Bearer fixture-access-fappen" http://localhost:8000/api/admin/groups
# 403
```

`/stregsystem/<room_id>/user/701/` needs a `Room` PK; the fixture creates none:

```sh
python manage.py shell -c "from stregsystem.models import Room; Room.objects.get_or_create(pk=1, defaults={'name': 'test', 'description': 'test'})"
```

ID token for `ada` via `fappen`: `sub` `701`, `username` `ada`, `name` `Ada Lovelace`, `groups` `["fit", "treo"]`.
