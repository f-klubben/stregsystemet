import dredd_hooks as hooks
import json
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
    # Skipped: needs a client-credentials token.
    "GET (200) /api/groups",
    "GET (401) /api/groups",
    "GET (403) /api/groups",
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
