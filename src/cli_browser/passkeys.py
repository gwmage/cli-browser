import json
import os
import sys
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from .page import http_url
from .vault import VaultError, _prompt_secret


def _origin(url: str) -> str:
    parts = urlsplit(http_url(url))
    if parts.scheme != "https" or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise VaultError("Supply the relying party's HTTPS origin without a path, query, or fragment.")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"https://{host}:{parts.port}" if parts.port not in {None, 443} else f"https://{host}"


def _input(file: Path) -> dict:
    options = json.loads(file.read_text(encoding="utf-8-sig"))
    if isinstance(options, dict) and "publicKey" in options:
        options = options["publicKey"]
    if not isinstance(options, dict) or not isinstance(options.get("challenge"), str):
        raise VaultError("Supply WebAuthn JSON options from the relying party, including its challenge.")
    return options


@contextmanager
def _devices():
    from fido2.hid import CtapHidDevice

    with ExitStack() as stack:
        devices = [stack.enter_context(closing(device)) for device in CtapHidDevice.list_devices()]
        yield devices


def _choose(devices: list, index: int | None):
    if not devices:
        raise VaultError("Connect an authorized FIDO2 USB security key.")
    if index is None and len(devices) != 1:
        raise VaultError("Choose a device index from passkey devices.")
    index = index if index is not None else 1
    if not 1 <= index <= len(devices):
        raise VaultError("The specified security key index is unavailable.")
    return devices[index - 1]


def _manage(args) -> dict:
    from fido2.ctap2 import ClientPin, CredentialManagement, Ctap2
    from fido2.utils import websafe_encode
    from fido2.webauthn import PublicKeyCredentialDescriptor

    if args.action == "remove" and not args.confirm:
        raise VaultError("Use --confirm to remove the specified passkey from the security key.")
    with _devices() as devices:
        ctap = Ctap2(_choose(devices, args.device))
        if not CredentialManagement.is_supported(ctap.info):
            raise VaultError("This security key does not support resident credential management.")
        pin = ClientPin(ctap)
        token = pin.get_pin_token(_prompt_secret("Security-key PIN: "), ClientPin.PERMISSION.CREDENTIAL_MGMT)
        manager = CredentialManagement(ctap, pin.protocol, token)
        fields = CredentialManagement.RESULT
        listed = []
        for party in manager.enumerate_rps():
            rp = party[fields.RP]["id"]
            if args.rp is not None and rp != args.rp:
                continue
            for row in manager.enumerate_creds(party[fields.RP_ID_HASH]):
                descriptor = row[fields.CREDENTIAL_ID]
                credential_id = websafe_encode(descriptor["id"])
                if args.action == "remove" and credential_id == args.id:
                    manager.delete_cred(PublicKeyCredentialDescriptor.from_dict(descriptor))
                    return {"rp": rp, "id": credential_id, "removed": True}
                user = row.get(fields.USER, {})
                listed.append({"rp": rp, "id": credential_id, "user": user.get("name"),
                               "display_name": user.get("displayName")})
        if args.action == "remove":
            raise VaultError("The specified credential was not found for that relying party.")
        return {"passkeys": listed}


def _invoke(client, args, options: dict) -> dict:
    from fido2.webauthn import PublicKeyCredentialCreationOptions, PublicKeyCredentialRequestOptions

    host = urlsplit(_origin(args.origin)).hostname
    try:
        if args.action == "register":
            rp = dict(options["rp"])
            rp.setdefault("id", host)
            parsed = PublicKeyCredentialCreationOptions.from_dict(options | {"rp": rp})
        else:
            parsed = PublicKeyCredentialRequestOptions.from_dict({"rpId": host} | options)
    except (KeyError, TypeError, ValueError) as exc:
        raise VaultError("The relying party's WebAuthn options are incomplete or invalid.") from exc
    if args.action == "register":
        return dict(client.make_credential(parsed))
    selection = client.get_assertion(parsed)
    count = len(selection.get_assertions())
    if args.account is None and count != 1:
        raise VaultError(f"The authenticator returned {count} accounts. Specify a one-based --account index.")
    index = args.account if args.account is not None else 1
    if not 1 <= index <= count:
        raise VaultError("The account index is outside the authenticator's response.")
    return dict(selection.get_response(index - 1))


def _exchange(args) -> dict:
    from fido2.client import DefaultClientDataCollector, Fido2Client, UserInteraction

    class Interaction(UserInteraction):
        def prompt_up(self):
            print("Touch the security key for this WebAuthn request.", file=sys.stderr, flush=True)

        def request_pin(self, permissions, rp_id):
            return _prompt_secret(f"Security-key PIN for {rp_id or 'this request'}: ")

    origin = _origin(args.origin)
    if args.output.exists() or args.output.is_symlink():
        raise VaultError("Choose a new output path for the WebAuthn response.")
    options = _input(args.options)
    collector = DefaultClientDataCollector(origin)
    backend = ("system" if sys.platform == "win32" else "usb") if args.backend == "auto" else args.backend
    if backend == "system" and sys.platform != "win32":
        raise VaultError("The system WebAuthn backend is available on Windows. Use a USB key on this platform.")
    if backend == "system" and args.device is not None:
        raise VaultError("Use --backend usb when choosing a security-key device index.")

    descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            if backend == "system":
                from fido2.client.windows import WindowsClient

                if not WindowsClient.is_available():
                    raise VaultError("Windows WebAuthn is unavailable on this device.")
                result = _invoke(WindowsClient(collector), args, options)
            else:
                with _devices() as devices:
                    result = _invoke(Fido2Client(_choose(devices, args.device), collector,
                                                user_interaction=Interaction()), args, options)
            json.dump(result, file, ensure_ascii=True)
    except BaseException:
        args.output.unlink(missing_ok=True)
        raise
    return {"origin": origin, "backend": backend, "path": str(args.output.absolute())}


def add_passkey_commands(commands) -> None:
    parser = commands.add_parser("passkey", help="Use standard WebAuthn with Windows or a FIDO2 security key.")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("devices", help="List attached FIDO2 USB devices.")
    listing = actions.add_parser("list", help="List resident passkeys on a USB security key.")
    listing.add_argument("--rp", metavar="RP_ID")
    remove = actions.add_parser("remove", help="Remove a resident passkey from a USB security key.")
    remove.add_argument("--rp", required=True, metavar="RP_ID")
    remove.add_argument("--id", required=True, metavar="CREDENTIAL_ID")
    remove.add_argument("--confirm", action="store_true")
    for sub in (listing, remove):
        sub.add_argument("--device", type=int, metavar="INDEX")
    for action in ("register", "authenticate"):
        sub = actions.add_parser(action, help="Answer a WebAuthn challenge issued by the relying party.")
        sub.add_argument("origin")
        sub.add_argument("--options", type=Path, required=True)
        sub.add_argument("--output", type=Path, required=True)
        sub.add_argument("--backend", choices=("auto", "system", "usb"), default="auto")
        sub.add_argument("--device", type=int, metavar="INDEX")
        if action == "authenticate":
            sub.add_argument("--account", type=int, metavar="INDEX")


def passkey_command(args) -> dict:
    try:
        from fido2.client import ClientError
        from fido2.ctap import CtapError
    except ImportError as exc:
        raise VaultError('Install passkey support with pip install -e ".[vault]".') from exc
    try:
        if args.action == "devices":
            with _devices() as devices:
                return {"devices": [{"index": i, "name": device.descriptor.product_name}
                                    for i, device in enumerate(devices, 1)]}
        if args.action in ("list", "remove"):
            return _manage(args)
        return _exchange(args)
    except (ClientError, CtapError) as exc:
        raise VaultError(f"WebAuthn authenticator returned {exc.code}.") from None
