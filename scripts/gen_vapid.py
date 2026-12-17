#!/usr/bin/env python3
"""Генерация пары VAPID-ключей для Web Push.

Выводит готовые строки для .env. После смены ключей старые подписки
устаревают — включите уведомления на устройствах заново.

Зависимости: pip install cryptography  (входит в pywebpush)
"""
import base64
import sys

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
except ImportError:
    print("Нужен пакет cryptography: pip install cryptography pywebpush")
    sys.exit(1)


def main() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_point = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    public_b64 = base64.urlsafe_b64encode(public_point).rstrip(b"=").decode()

    print("# Добавьте в .env (одной строкой, \\n внутри PEM заменены на |):")
    print(f"VAPID_PUBLIC_KEY={public_b64}")
    # Многострочный PEM в .env неудобен — кодируем в base64 целиком
    import base64 as b64mod

    pem_b64 = b64mod.standard_b64encode(private_pem.encode()).decode()
    print(f"VAPID_PRIVATE_KEY=pem64:{pem_b64}")
    print()
    print("# Приложение понимает как PEM целиком, так и формат pem64:…")
    print("# Либо сгенерируйте ключи прямо в админке: «Уведомления» → «Сгенерировать».")


if __name__ == "__main__":
    main()
