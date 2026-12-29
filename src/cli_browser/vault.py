import json
import warnings
from getpass import GetPassWarning, getpass

from .page import http_url
from .profiles import origin

_SYSTEM_BACKENDS = {
    "keyring.backends.Windows", "keyring.backends.macOS", "keyring.backends.SecretService",
    "keyring.backends.kwallet", "keyring.backends.libsecret",
}


class VaultError(ValueError):
    pass


def _service(url: str) -> str:
    scheme, host, port = origin(http_url(url))
    if scheme != "https" and host not in {"localhost", "127.0.0.1", "::1"}:
        raise VaultError("Saved web logins require HTTPS outside localhost.")
    return f"cli-browser/v1/{scheme}/{host}/{port}"


def _backend():
    try:
        import keyring
    except ImportError as exc:
        raise VaultError('Install operating-system credential storage with pip install -e ".[vault]".') from exc
    backend = keyring.get_keyring()
    candidates = backend.backends if backend.__class__.__module__ == "keyring.backends.chainer" else [backend]
    for candidate in candidates:
        if candidate.__class__.__module__ in _SYSTEM_BACKENDS and candidate.priority > 0:
            return candidate
    raise VaultError("Configure a supported operating-system keyring.")


def read_login(url: str, label: str) -> tuple[str, str]:
    encoded = _backend().get_password(_service(url), label)
    if encoded is None:
        raise VaultError("This origin has no saved login with that label.")
    value = json.loads(encoded)
    return value["username"], value["password"]


def _prompt_secret(prompt: str) -> str:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            return getpass(prompt)
    except GetPassWarning as exc:
        raise VaultError("Use an interactive terminal to enter the secret securely.") from exc


def add_vault_commands(commands) -> None:
    vault = commands.add_parser("vault", help="Manage origin-bound browser logins in the operating-system keyring.")
    actions = vault.add_subparsers(dest="action", required=True)
    for action in ("set", "status", "remove"):
        parser = actions.add_parser(action)
        parser.add_argument("origin")
        parser.add_argument("label")
        if action == "set":
            parser.add_argument("--username", required=True)
            parser.add_argument("--replace", action="store_true", help="Replace the login saved under this label.")


def vault_command(args) -> dict:
    backend = _backend()
    service = _service(args.origin)
    exists = backend.get_password(service, args.label) is not None
    if args.action == "set":
        if exists and not args.replace:
            raise VaultError("This login already exists. Use --replace to update it.")
        password = _prompt_secret("Password: ")
        if not password:
            raise VaultError("Enter a non-empty password.")
        backend.set_password(service, args.label, json.dumps({"username": args.username, "password": password}))
        return {"label": args.label, "saved": True}
    if args.action == "remove" and exists:
        backend.delete_password(service, args.label)
        return {"label": args.label, "removed": True}
    return {"label": args.label, "saved": exists}
