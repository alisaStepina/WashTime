"""Configure local Yandex SMTP without showing or transmitting credentials."""
from pathlib import Path
from getpass import getpass
from secrets import token_urlsafe
import re
from dotenv import dotenv_values, set_key

path = Path(__file__).resolve().parent / '.env'
email = input('Yandex email address: ').strip()
if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
    raise SystemExit('Invalid email address.')
password = getpass('Yandex application password (hidden): ').strip()
if not password or '\n' in password or '\r' in password:
    raise SystemExit('Invalid application password.')
old = dotenv_values(path) if path.exists() else {}
for key, value in {
    'WASHTIME_EMAIL_MODE': 'yandex',
    'WASHTIME_FROM_EMAIL': email,
    'WASHTIME_SMTP_PASSWORD': password,
    'WASHTIME_OTP_SECRET': old.get('WASHTIME_OTP_SECRET') or token_urlsafe(48),
    'WASHTIME_SECURE_COOKIES': '0',
}.items():
    set_key(str(path), key, value)
try:
    path.chmod(0o600)
except OSError:
    pass
print('Saved local settings. Run start_windows.bat or start_mac_linux.sh.')
