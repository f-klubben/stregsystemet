# Dinero bookkeeping of MobilePay payouts

Every time Vipps MobilePay pays out to the bank account, `createdineropayoutvouchers` creates a
manual voucher ("finansbilag") in Dinero for the treasurer.

Vipps MobilePay has no webhook for payouts, so the command reads the Report API *funds* ledger
(same credentials as `importmobilepaypayments`, `stregsystem/vipps-tokens.json`) and finds the
`payout-scheduled` entries. Everything since the previous payout is booked on that payout's voucher:

| Entries          | Debit      | Credit     |
|------------------|------------|------------|
| `capture`        | `clearing` | `deposits` |
| `refund`         | `deposits` | `clearing` |
| `fees-retained`  | `fees`     | `clearing` |
| other/unknown    | `other` ↔ `clearing` (depending on sign) | |
| payout           | `bank`     | `clearing` |

Vipps MobilePay has no webhook or endpoint for payouts ("There is currently no endpoint to report on
payouts" — Report API settlement docs; the Webhooks API only has ePayment/Recurring/Login/QR/Donations
events), so the ledger is the only source. The payout line includes the text on the bank transfer
(`reference`, DK/FI) so it can be matched in Dinero's bank reconciliation. Note that the voucher is
dated on the day the payout is *scheduled*; the money typically arrives in the bank 1–2 days later.

`clearing` is a balance account ("MobilePay tilgodehavende") which then always equals the money
held at Vipps MobilePay.

## Setup

1. Create an API client for the Dinero public API (Visma Developer Portal, client credentials,
   scopes `dineropublicapi:read dineropublicapi:write`) and grant it access to the organization.
2. Copy `stregsystem/dinero-tokens.example.json` to `stregsystem/dinero-tokens.json` (gitignored) and fill in
   `client_id`, `client_secret`, `organization_id` (and `tenant_id` if Visma Connect requires it).
3. Set the account numbers in `accounts` to the ones in our chart of accounts. `other` is optional
   (defaults to `fees`). `vat_codes` is optional; `"none"` suppresses VAT, leaving it out uses the
   account's default VAT code.
4. `auto_book: false` (default) leaves the vouchers as drafts for the treasurer to check and book in Dinero.
   Set it to `true` to book automatically.
5. First run: pass the day after the last payout that was booked by hand:

   ```sh
   ./manage.py createdineropayoutvouchers --since 2026-12-01
   ```

   After that, run it daily from cron without arguments. Ledger dates are only read once Vipps has
   closed them, so a payout shows up the day after it happens.

Use `--sync-only` to only read the ledger without contacting Dinero. Payouts and their entries
are visible in the Django admin under *Vipps payouts*, where failed vouchers can be retried.
