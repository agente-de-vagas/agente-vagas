"""
Cofre do currículo: criptografa o curriculo.pdf para ele poder ficar num
repositório PÚBLICO sem que ninguém consiga ler.

USO (no seu computador, dentro da pasta do projeto):
    python cofre.py

  - Lê curriculo.pdf e gera curriculo.pdf.enc (este sim vai para o GitHub).
  - Pede uma senha. Se você deixar em branco, ele cria uma senha forte.
  - Guarde a senha no Secret CURRICULO_SENHA do GitHub.
  - O curriculo.pdf original NUNCA é enviado (está no .gitignore).

Criptografia: AES (Fernet) com chave derivada da senha via PBKDF2-SHA256.
"""

from __future__ import annotations

import base64
import getpass
import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

CABECALHO = b"AGV1"
ITERACOES = 600_000


def _chave(senha: str, sal: bytes) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=sal, iterations=ITERACOES)
    return base64.urlsafe_b64encode(kdf.derive(senha.encode("utf-8")))


def cifrar(dados: bytes, senha: str) -> bytes:
    sal = secrets.token_bytes(16)
    return CABECALHO + sal + Fernet(_chave(senha, sal)).encrypt(dados)


def decifrar(pacote: bytes, senha: str) -> bytes:
    if not pacote.startswith(CABECALHO):
        raise ValueError("arquivo não foi gerado pelo cofre.py")
    sal, token = pacote[4:20], pacote[20:]
    try:
        return Fernet(_chave(senha, sal)).decrypt(token)
    except InvalidToken:
        raise ValueError("senha errada (confira o Secret CURRICULO_SENHA)") from None


def main() -> int:
    pasta = Path(__file__).resolve().parent
    origem, destino = pasta / "curriculo.pdf", pasta / "curriculo.pdf.enc"
    if not origem.exists():
        print("Coloque seu currículo nesta pasta com o nome curriculo.pdf e rode de novo.")
        return 1
    senha = getpass.getpass("Senha para o currículo (Enter = gerar uma forte): ").strip()
    if not senha:
        senha = secrets.token_urlsafe(24)
        print(f"\nSenha gerada (copie para o Secret CURRICULO_SENHA):\n\n    {senha}\n")
    destino.write_bytes(cifrar(origem.read_bytes(), senha))
    assert decifrar(destino.read_bytes(), senha) == origem.read_bytes()
    print(f"OK: {destino.name} criado. Envie ESTE arquivo ao GitHub; o curriculo.pdf fica só com você.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
