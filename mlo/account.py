"""Conta única do modo servidor (NAS): data_dir/account.json com senha e código de recuperação em hash scrypt.

Só guarda hashes; a senha e o código nunca são gravados nem escritos em log.
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
from pathlib import Path

FILE = "account.json"
MIN_PASSWORD = 8
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sem 0/O/1/I
_N, _R, _P = 2 ** 14, 8, 1
_LOCK = threading.Lock()


def _path(data_dir) -> Path:
    return Path(data_dir) / FILE


def _hash(secret: str, salt: bytes) -> bytes:
    return hashlib.scrypt(secret.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P)


def _norm_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch in ALPHABET)


def _make_code() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(20))
    return "-".join(raw[i:i + 5] for i in range(0, 20, 5))


def _same_user(a: str, b: str) -> bool:
    return hmac.compare_digest((a or "").strip().casefold().encode(), (b or "").strip().casefold().encode())


def load(data_dir) -> dict | None:
    try:
        data = json.loads(_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    need = ("user", "name", "hash", "salt", "rhash", "rsalt", "gen")
    return data if isinstance(data, dict) and all(k in data for k in need) else None


def exists(data_dir) -> bool:
    """O arquivo existe (mesmo estragado): nunca volta ao primeiro acesso por causa de um arquivo ilegível."""
    return _path(data_dir).exists()


def unreadable(data_dir) -> bool:
    return exists(data_dir) and load(data_dir) is None


def _save(data_dir, acc: dict) -> None:
    """Escrita atômica, criada já com permissão 600."""
    f = _path(data_dir)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{FILE}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(acc, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, f)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _check_password(p: str) -> None:
    if len(p or "") < MIN_PASSWORD:
        raise ValueError(f"A senha precisa ter pelo menos {MIN_PASSWORD} caracteres")


def _check_user(user: str) -> str:
    user = (user or "").strip()
    if not user or len(user) > 64 or any(c.isspace() for c in user):
        raise ValueError("Usuário inválido (sem espaços, até 64 caracteres)")
    return user


def _with_password(acc: dict, password: str) -> None:
    salt = secrets.token_bytes(16)
    acc["salt"], acc["hash"] = salt.hex(), _hash(password, salt).hex()


def _with_code(acc: dict) -> str:
    code = _make_code()
    salt = secrets.token_bytes(16)
    acc["rsalt"], acc["rhash"] = salt.hex(), _hash(_norm_code(code), salt).hex()
    return code


def create(data_dir, user: str, name: str, password: str) -> str:
    """Cria a conta e devolve o código de recuperação (a única vez em que ele aparece)."""
    user = _check_user(user)
    _check_password(password)
    with _LOCK:
        if exists(data_dir):
            raise FileExistsError("A conta já existe")
        acc = {"user": user, "name": (name or "").strip()[:80] or user, "gen": 0}
        _with_password(acc, password)
        code = _with_code(acc)
        _save(data_dir, acc)
    return code


def check(data_dir, user: str, password: str) -> bool:
    acc = load(data_dir)
    if not acc:
        return False
    got = _hash(password or "", bytes.fromhex(acc["salt"]))  # sempre calcula: tempo igual com usuário errado
    ok_pw = hmac.compare_digest(got, bytes.fromhex(acc["hash"]))
    return _same_user(acc["user"], user) and ok_pw


def _need(data_dir) -> dict:
    acc = load(data_dir)
    if not acc:
        raise ValueError("Sem conta")
    return acc


def change_password(data_dir, current: str, new: str) -> None:
    _check_password(new)
    with _LOCK:
        acc = _need(data_dir)
        if not hmac.compare_digest(_hash(current or "", bytes.fromhex(acc["salt"])), bytes.fromhex(acc["hash"])):
            raise ValueError("Senha atual errada")
        _with_password(acc, new)
        _save(data_dir, acc)


def update_profile(data_dir, user: str, name: str) -> None:
    user = _check_user(user)
    with _LOCK:
        acc = _need(data_dir)
        acc["user"], acc["name"] = user, (name or "").strip()[:80] or user
        _save(data_dir, acc)


def recover(data_dir, user: str, code: str, new_password: str) -> str:
    """Confere o código, troca a senha e devolve um código novo (o antigo deixa de valer)."""
    _check_password(new_password)
    with _LOCK:
        acc = load(data_dir)
        if not acc or not acc["rhash"]:
            raise ValueError("Usuário ou código errado")
        got = _hash(_norm_code(code), bytes.fromhex(acc["rsalt"]))
        if not (hmac.compare_digest(got, bytes.fromhex(acc["rhash"])) and _same_user(acc["user"], user)):
            raise ValueError("Usuário ou código errado")
        _with_password(acc, new_password)
        new = _with_code(acc)
        _save(data_dir, acc)
    return new


def new_code(data_dir) -> str:
    with _LOCK:
        acc = _need(data_dir)
        code = _with_code(acc)
        _save(data_dir, acc)
    return code


def bump(data_dir) -> None:
    """Derruba as sessões abertas em todos os aparelhos."""
    with _LOCK:
        acc = _need(data_dir)
        acc["gen"] = int(acc["gen"]) + 1
        _save(data_dir, acc)


def migrate_env(data_dir, password: str) -> None:
    """Quem já usava TAGWISE_PASSWORD: cria a conta `admin` com essa senha (sem código; o Perfil oferece gerar)."""
    with _LOCK:
        if exists(data_dir):
            return
        acc = {"user": "admin", "name": "admin", "gen": 0}
        _with_password(acc, password)  # sem mínimo de tamanho: a senha antiga continua valendo
        acc["rsalt"], acc["rhash"] = "", ""  # sem código: recover() nunca confere com vazio
        _save(data_dir, acc)


def has_code(acc: dict | None) -> bool:
    return bool(acc and acc.get("rhash"))


def session_key(data_dir) -> bytes | None:
    """Material que assina as sessões: trocar a senha ou 'sair de todos' muda isto."""
    acc = load(data_dir)
    return hashlib.sha256(f"{acc['hash']}:{acc['gen']}".encode()).digest() if acc else None
