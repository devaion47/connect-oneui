#!/usr/bin/env python3
"""무선 업데이트의 서명 키: RSA-4096, SHA256withRSA(PKCS#1 v1.5). 단말은 java.security만으로 확인한다.

비밀 키가 있는 사람은 단말에 어떤 system이든 올릴 수 있다. 산출물 폴더의 keys/에 두고, 저장소나 올릴 폴더에는 두지 않는다.
단말은 처음 깔린 빌드의 키로 서명한 업데이트만 받는다. 그래서 빌드가 키를 알아서 만들지 않고, 이 파일을 실행해 만들거나
쓰던 키를 가져온다(--from).
"""
import argparse
import base64
import hashlib
import os
from pathlib import Path
import sys

from Cryptodome.Hash import SHA256
from Cryptodome.PublicKey import RSA
from Cryptodome.Signature import pkcs1_15

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.i18n import t  # noqa: E402

BITS = 4096


def write(path, pem):
    """소유자만 읽는 새 파일로 쓴다. 파일이 이미 있으면 FileExistsError다(덮어쓰면 단말이 업데이트를 못 받는다)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
    except OSError:  # 쓰다 만 파일이 남으면 다음부터 '이미 있는 키'로 보인다
        path.unlink()
        raise


def create(path, bits=None):
    """새 키를 만들어 path에 쓴다."""
    key = RSA.generate(bits or BITS)  # 만들다 멈추면 빈 키 파일이 남지 않게 먼저 만든다
    write(Path(path), key.export_key(format="PEM", pkcs=8) + b"\n")
    return key


def load(path):
    """path의 비밀 키. 키가 아니거나 공개 키, 암호가 걸린 키면 ValueError다."""
    data = Path(path).read_bytes()
    try:
        key = RSA.import_key(data)
    except (ValueError, IndexError, TypeError):
        key = None
    if not key or not key.has_private():
        raise ValueError(t("ota_keys.not_key", path=path))
    return key


def public_der(key):
    """X.509 SubjectPublicKeyInfo(DER). 이미지에 이대로 들어가고 Java는 X509EncodedKeySpec로 읽는다."""
    return key.public_key().export_key(format="DER")


def key_id(der):
    """공개 키의 이름. 목록의 서명 줄과 이미지 안의 파일 이름에 쓴다."""
    return hashlib.sha256(der).hexdigest()[:16]


def folder(key):
    """서버에서 업데이트를 두는 폴더 이름. 삼성 파일이 들어 있어 남이 찾지 못해야 하므로 비밀 키에서 만든다. 키가 같으면 늘 같다."""
    return hashlib.sha256(f"npay-ota-folder {key.d:x}".encode()).hexdigest()[:32]


def sign(key, data):
    return base64.b64encode(pkcs1_15.new(key).sign(SHA256.new(data))).decode()


def verify(der, data, signature):
    try:
        pkcs1_15.new(RSA.import_key(der)).verify(SHA256.new(data), base64.b64decode(signature, validate=True))
        return True
    except (ValueError, TypeError):
        return False


def arg_parser():
    p = argparse.ArgumentParser(description=t("ota_keys.help.description"))
    p.add_argument("path", type=Path, metavar="PEM", help=t("ota_keys.help.path"))
    p.add_argument("--from", dest="source", type=Path, metavar="PEM", help=t("ota_keys.help.from"))
    p.add_argument("--id", help=t("ota_keys.help.id"))
    return p


def main(argv=None):
    args = arg_parser().parse_args(argv)
    if args.path.exists():
        raise ValueError(t("ota_keys.exists", path=args.path))
    if args.id and not args.source:
        raise ValueError(t("ota_keys.id_alone"))
    if not args.source:
        create(args.path)
        print(t("ota_keys.created", path=args.path))
        return
    if not args.source.is_file():
        raise ValueError(t("ota_keys.missing", path=args.source))
    if args.id not in (None, key_id(public_der(load(args.source)))):
        raise ValueError(t("ota_keys.other", path=args.source))
    write(args.path, args.source.read_bytes())
    print(t("ota_keys.kept", path=args.path))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as e:
        raise SystemExit(str(e))
