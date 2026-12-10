import os

# Testowe klucze ustawiane przed importem gateway.main (brama bez kluczy nie startuje).
# pytest wczytuje conftest.py przed modułami testów, więc wartości są gotowe na czas importu.
TEST_CLIENT_KEY = "test-client-key"
TEST_ADMIN_KEY = "test-admin-key"

os.environ["GATEWAY_API_KEY"] = TEST_CLIENT_KEY
os.environ["GATEWAY_ADMIN_KEY"] = TEST_ADMIN_KEY
