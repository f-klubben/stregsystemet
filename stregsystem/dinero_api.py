"""
Minimal client for the Dinero public API (https://api.dinero.dk/openapi/index.html).

Only the parts needed by the treasurer's bookkeeping automation are implemented:
creating and booking manual vouchers ("finansbilag").

Configuration lives in ``stregsystem/dinero-tokens.json`` (gitignored, see
``dinero-tokens.example.json``). Like the Vipps integration it is a separate file
rather than Django settings, since the cached access token is written back to it.
"""

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import requests


class DineroConfigError(Exception):
    pass


class DineroAPI(object):
    api_endpoint = 'https://api.dinero.dk'
    token_endpoint = 'https://connect.visma.com/connect/token'
    scopes = 'dineropublicapi:read dineropublicapi:write'

    config_file = Path(__file__).parent / 'dinero-tokens.json'
    timeout = 30

    # Account roles every voucher needs. See dinero-tokens.example.json.
    required_accounts = ('bank', 'clearing', 'deposits', 'fees')

    logger = logging.getLogger(__name__)

    def __init__(self, config: Optional[dict] = None, config_file: Optional[Path] = None):
        if config_file is not None:
            self.config_file = Path(config_file)
        self._persist = config is None
        self.config = config if config is not None else self._read_config()
        self._validate_config()

    # ---------------------------------------------------------------- config

    def _read_config(self) -> dict:
        try:
            with open(self.config_file, 'r') as f:
                return json.load(f)
        except FileNotFoundError:
            raise DineroConfigError(
                f"Dinero config file '{self.config_file}' is missing. "
                f"Copy dinero-tokens.example.json and fill in the values."
            )

    def _write_config(self):
        if not self._persist:
            return
        with open(self.config_file, 'w') as f:
            json.dump(self.config, f, indent=2)

    def _validate_config(self):
        missing = [k for k in ('client_id', 'client_secret', 'organization_id') if not self.config.get(k)]
        accounts = self.config.get('accounts') or {}
        missing += [f'accounts.{k}' for k in self.required_accounts if not accounts.get(k)]
        if missing:
            raise DineroConfigError(f"Dinero config is missing: {', '.join(missing)}")

    @property
    def organization_id(self) -> str:
        return str(self.config['organization_id'])

    @property
    def accounts(self) -> dict:
        return self.config['accounts']

    @property
    def vat_codes(self) -> dict:
        return self.config.get('vat_codes') or {}

    @property
    def auto_book(self) -> bool:
        return bool(self.config.get('auto_book', False))

    # ------------------------------------------------------------------ auth

    def _refresh_access_token(self):
        payload = {
            'grant_type': 'client_credentials',
            'client_id': self.config['client_id'],
            'client_secret': self.config['client_secret'],
            'scope': self.scopes,
        }
        # Visma Connect needs the tenant when the client has access to several organizations.
        if self.config.get('tenant_id'):
            payload['tenant_id'] = self.config['tenant_id']

        response = requests.post(self.token_endpoint, data=payload, timeout=self.timeout)
        response.raise_for_status()
        body = response.json()
        expires = datetime.now() + timedelta(seconds=int(body.get('expires_in', 3600)) - 60)
        self.config['access_token'] = body['access_token']
        self.config['access_token_timeout'] = expires.isoformat(timespec='seconds')
        self._write_config()

    def _access_token(self) -> str:
        timeout = self.config.get('access_token_timeout')
        if not self.config.get('access_token') or not timeout or datetime.now() >= datetime.fromisoformat(timeout):
            self._refresh_access_token()
        return self.config['access_token']

    def _request(self, method: str, path: str, **kwargs) -> dict:
        url = f"{self.api_endpoint}/v1/{self.organization_id}/{path}"
        headers = {
            'Authorization': f'Bearer {self._access_token()}',
            'Accept': 'application/json',
        }
        response = requests.request(method, url, headers=headers, timeout=self.timeout, **kwargs)
        if not response.ok:
            # Dinero returns useful validation messages in the body; surface them.
            raise requests.HTTPError(
                f"Dinero {method} {path} failed with {response.status_code}: {response.text[:1000]}",
                response=response,
            )
        return response.json() if response.content else {}

    # -------------------------------------------------------------- vouchers

    def create_manual_voucher(self, voucher_date: str, lines: list, external_reference: Optional[str] = None) -> dict:
        """
        Creates a draft manual voucher ("finansbilag").
        :param voucher_date: YYYY-MM-DD
        :param lines: list of ManuelVoucherLineCreateModel dicts
        :return: ManuelVoucherReadModel (contains 'Guid' and 'Timestamp')
        """
        body = {'VoucherDate': voucher_date, 'Lines': lines}
        if external_reference:
            body['ExternalReference'] = external_reference[:128]
        return self._request('POST', 'vouchers/manuel', json=body)

    def book_manual_voucher(self, guid: str, timestamp: str) -> dict:
        """Books a draft manual voucher so it affects the books."""
        return self._request('POST', f'vouchers/manuel/{guid}/book', json={'Timestamp': timestamp})
