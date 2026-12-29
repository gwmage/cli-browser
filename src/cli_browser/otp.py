from time import time

from .vault import VaultError, _backend, _prompt_secret, _service


def _totp(secret: str):
    try:
        import pyotp
    except ImportError as exc:
        raise VaultError('Install TOTP support with pip install -e ".[vault]".') from exc
    try:
        if secret.startswith("otpauth://"):
            value = pyotp.parse_uri(secret)
        else:
            value = pyotp.TOTP("".join(secret.split()).upper())
        if type(value) is not pyotp.TOTP or value.interval <= 0 or not value.byte_secret():
            raise ValueError
        return value
    except (ValueError, TypeError) as exc:
        raise VaultError("Enter a valid TOTP setup URI or Base32 secret.") from exc


def _key(url: str) -> str:
    return "totp/" + _service(url)


def read_code(url: str, label: str, at: float | None = None) -> dict:
    saved = _backend().get_password(_key(url), label)
    if saved is None:
        raise VaultError("This origin has no saved TOTP entry with that label.")
    token = _totp(saved)
    now = int(time() if at is None else at)
    return {"label": label, "code": token.at(now), "valid_for_seconds": token.interval - now % token.interval}


def add_otp_commands(commands) -> None:
    command = commands.add_parser("otp", help="Manage origin-bound TOTP secrets with the operating-system keyring.")
    actions = command.add_subparsers(dest="action", required=True)
    for action in ("set", "code", "status", "remove"):
        parser = actions.add_parser(action)
        parser.add_argument("origin")
        parser.add_argument("label")
        if action == "set":
            parser.add_argument("--replace", action="store_true")


def otp_command(args) -> dict:
    if args.action == "code":
        return read_code(args.origin, args.label)
    backend = _backend()
    service = _key(args.origin)
    saved = backend.get_password(service, args.label) is not None
    if args.action == "set":
        if saved and not args.replace:
            raise VaultError("This TOTP entry already exists. Use --replace to update it.")
        token = _totp(_prompt_secret("TOTP setup URI or Base32 secret: ").strip())
        backend.set_password(service, args.label, token.provisioning_uri(name=args.label))
        saved = True
    elif args.action == "remove" and saved:
        backend.delete_password(service, args.label)
        saved = False
    return {"label": args.label, "saved": saved}
