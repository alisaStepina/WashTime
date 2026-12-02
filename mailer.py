"""Email delivery; console mode is explicitly local-only."""
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
import urllib.request


def make_sender(mode, secure):
    if mode == 'console':
        if secure or os.getenv('RENDER'):
            raise RuntimeError('Console email mode is forbidden in production')
        def send(email, code):
            print(f'[LOCAL DEMO ONLY] {email}: {code}', flush=True)
        return send
    if mode == 'yandex':
        sender = os.getenv('WASHTIME_FROM_EMAIL', '').strip()
        password = os.getenv('WASHTIME_SMTP_PASSWORD', '')
        if not sender or not password:
            raise RuntimeError('Configure WASHTIME_FROM_EMAIL and WASHTIME_SMTP_PASSWORD')
        def send(email, code):
            message = EmailMessage()
            message['From'] = sender
            message['To'] = email
            message['Subject'] = 'WashTime — подтверждение регистрации'
            message.set_content(f'Код подтверждения WashTime: {code}. Действует 10 минут. Если вы не регистрировались, проигнорируйте письмо.')
            with smtplib.SMTP_SSL('smtp.yandex.ru', 465, timeout=15, context=ssl.create_default_context()) as client:
                client.login(sender, password)
                if client.send_message(message):
                    raise RuntimeError('Email rejected')
        return send
    if mode == 'brevo':
        key = os.getenv('BREVO_API_KEY')
        sender = os.getenv('WASHTIME_FROM_EMAIL')
        if not key or not sender:
            raise RuntimeError('Configure BREVO_API_KEY and WASHTIME_FROM_EMAIL')
        def send(email, code):
            body = json.dumps({'sender': {'name':'WashTime','email':sender}, 'to':[{'email':email}], 'subject':'WashTime — подтверждение регистрации', 'textContent':f'Код подтверждения WashTime: {code}. Действует 10 минут. Если вы не регистрировались, проигнорируйте письмо.'}).encode()
            request = urllib.request.Request('https://api.brevo.com/v3/smtp/email', data=body, headers={'api-key':key,'Content-Type':'application/json','Accept':'application/json'}, method='POST')
            with urllib.request.urlopen(request, timeout=10) as response:
                if response.status not in (200, 201, 202): raise RuntimeError('Email rejected')
        return send
    if mode != 'disabled': raise RuntimeError('Unknown WASHTIME_EMAIL_MODE')
    def send(email, code): raise RuntimeError('Email delivery is not configured')
    return send
