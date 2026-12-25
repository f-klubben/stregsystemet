import dredd_hooks as hooks
import json
import requests
from utils import update_query_parameter_values, update_dictionary_values, replace_json_dictionary_values

not_found_parameter_values = {
    'room_id': 1,
    'member_id': 1,
    'username': "404_user",
}

skipped_endpoints = [
    "GET (400) /api/member/payment/qr?username=kresten", # Skipped: test can't be implemented properly in OpenAPI
    "GET (404) /api/sale/intent/a3f2c1d4-88b0-4e2a-9c3e-1f5b6d7e8a9b",
    "GET (200) /api/sale/intent/a3f2c1d4-88b0-4e2a-9c3e-1f5b6d7e8a9b",
    "GET (200) /api/member/otp",
    "GET (401) /api/member/otp",
    "GET (403) /api/member/otp",
    "GET (404) /api/member/otp",
]

@hooks.before_each
def skip_endpoint(transaction):
    if transaction['id'] in skipped_endpoints:
        print(f"Skipping endpoint: {transaction['id']}")
        transaction['skip'] = True


# https://dredd.org/en/latest/data-structures.html#transaction-object
@hooks.before_each
def replace_4xx_parameter_values(transaction):
    """
    It isn't possible to specify individual parameter example values for each response type in OpenAPI.
    To properly test the return value of not-found parameters, replace all parameters.
    """
    replace_username = transaction['expected']['statusCode'][0] == '4'

    if transaction['id'].startswith("POST"):
        # Signup is opposite, since we want to sign up a user that doesn't already exist.
        if transaction['id'].endswith("/api/signup"):
            replace_username = not replace_username

        if replace_username:
            transaction['request']['body'] = replace_json_dictionary_values(
                transaction['request']['body'],
                not_found_parameter_values)
    else:
        if replace_username:
            new_path = update_query_parameter_values(transaction['fullPath'], not_found_parameter_values)
            print(f"Update endpoint path, from '{transaction['fullPath']}' to '{new_path}'")
            transaction['fullPath'] = new_path
            transaction['request']['uri'] = new_path


def _service_token(transaction, scope):
    endpoint = f"{transaction['protocol']}//{transaction['host']}:{transaction['port']}"
    response = requests.post(
        f"{endpoint}/o/token/",
        data={"grant_type": "client_credentials", "client_id": "dredd", "client_secret": "dredd", "scope": scope},
    )
    response.raise_for_status()
    return response.json()["access_token"]


@hooks.before_each
def authorize_group_members(transaction):
    """The endpoint wants a service token, so send one matching the response under test."""
    if transaction["fullPath"] != "/api/admin/groups":
        return

    expected = transaction["expected"]["statusCode"]
    if expected == "401":
        token = "invalid"
    else:
        token = _service_token(transaction, "perform_sale" if expected == "403" else "group_members")
    transaction["request"]["headers"]["Authorization"] = f"Bearer {token}"
