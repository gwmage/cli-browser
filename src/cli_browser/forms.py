from urllib.parse import urlencode, urlsplit

from bs4 import BeautifulSoup, Tag

from .browser import Browser, BrowserError
from .page import Page, document_base, resolve_url
from .transfers import Multipart, Upload

Fields = dict[str, str | list[str] | None]
_ENCODING = "application/x-www-form-urlencoded"
_MULTIPART = "multipart/form-data"


def _disabled(control: Tag) -> bool:
    if control.has_attr("disabled"):
        return True
    for fieldset in control.find_parents("fieldset", disabled=True):
        legend = fieldset.find("legend", recursive=False)
        if legend is None or not any(parent is legend for parent in control.parents):
            return True
    return False


def _controls(document: BeautifulSoup) -> list[tuple[Tag, list[Tag]]]:
    forms = [form for form in document.find_all("form") if not form.find_parent("template")]
    owned: dict[int, list[Tag]] = {id(form): [] for form in forms}
    for item in document.find_all(["input", "select", "textarea", "button"]):
        if item.find_parent(["datalist", "template"]) or _disabled(item):
            continue
        if item.has_attr("form"):
            owner = document.find(id=item["form"]) if item["form"] else None
        else:
            owner = item.find_parent("form")
        if id(owner) in owned:
            owned[id(owner)].append(item)
    return [(form, owned[id(form)]) for form in forms]


def _type(control: Tag) -> str:
    if control.name == "input":
        return control.get("type", "text").strip().lower() or "text"
    if control.name == "button":
        kind = control.get("type", "submit").strip().lower()
        return kind if kind in {"reset", "button"} else "submit"
    return control.name


def _buttons(controls: list[Tag]) -> dict[str, Tag]:
    return {f"b{i}": button for i, button in enumerate((c for c in controls if _type(c) == "submit"), 1)}


def _options(control: Tag) -> list[Tag]:
    return [option for option in control.find_all("option")
            if not option.has_attr("disabled") and not option.find_parent("optgroup", disabled=True)]


def _default_values(control: Tag, kind: str) -> list[str]:
    if kind == "textarea":
        return [control.get_text()]
    if kind == "select":
        options = _options(control)
        selected = [option for option in options if option.has_attr("selected")]
        if not control.has_attr("multiple"):
            selected = selected[-1:] or options[:1]
        return [option.get("value", option.get_text(" ", strip=True)) for option in selected]
    if kind in {"checkbox", "radio"}:
        return [control.get("value", "on")] if control.has_attr("checked") else []
    return [control.get("value", "")]


def _destination(page: Page, document: BeautifulSoup, form: Tag, button: Tag | None = None) -> tuple[str | None, str, str]:
    action = button.get("formaction") if button is not None and button.has_attr("formaction") else form.get("action")
    method = button.get("formmethod") if button is not None and button.has_attr("formmethod") else form.get("method")
    encoding = button.get("formenctype") if button is not None and button.has_attr("formenctype") else form.get("enctype")
    url = resolve_url(document_base(document, page.url), action) if action and action.strip() else page.url
    return url, (method or "GET").strip().upper(), (encoding or _ENCODING).strip().lower()


def list_forms(page: Page) -> dict:
    document = page.document()
    forms = []
    for index, (form, controls) in enumerate(_controls(document), 1):
        url, method, encoding = _destination(page, document, form)
        fields = []
        for item in controls:
            kind, name = _type(item), item.get("name")
            if not name or kind in {"hidden", "submit", "image", "reset", "button"}:
                continue
            info = {"name": name, "type": kind, "required": item.has_attr("required")}
            if kind == "select":
                info["options"] = [option.get("value", option.get_text(" ", strip=True)) for option in _options(item)]
            elif kind in {"checkbox", "radio"}:
                info["value"] = item.get("value", "on")
            elif kind == "file":
                info.update(accept=item.get("accept"), multiple=item.has_attr("multiple"))
            fields.append(info)
        buttons = []
        for ref, button in _buttons(controls).items():
            target, verb, _ = _destination(page, document, form, button)
            buttons.append({"ref": ref, "text": button.get_text(" ", strip=True) or button.get("value", ""),
                            "action": target, "method": verb})
        forms.append({"ref": f"f{index}", "action": url, "method": method, "encoding": encoding,
                      "fields": fields, "buttons": buttons})
    return {"url": page.url, "forms": forms}


def submit_form(
    browser: Browser, ref: str, fields: Fields, submitter: str | None = None, *, files: list[Upload] | None = None,
) -> Page:
    page = browser.page
    document = page.document()
    forms = {f"f{i}": entry for i, entry in enumerate(_controls(document), 1)}
    if ref not in forms:
        raise BrowserError("Form reference is missing from the current page.")
    form, controls = forms[ref]
    button = _buttons(controls).get(submitter) if submitter else None
    if submitter and button is None:
        raise BrowserError("Submit button is missing from this form.")
    url, method, encoding = _destination(page, document, form, button)
    if url is None or method not in {"GET", "POST"} or (method == "POST" and encoding not in {_ENCODING, _MULTIPART}):
        raise BrowserError("HTML submission requires an HTTP(S) GET or a URL-encoded or multipart POST form.")
    if files:
        if method != "POST" or encoding != _MULTIPART:
            raise BrowserError("File fields require a multipart POST form.")
        file_fields = {control.get("name") for control in controls if _type(control) == "file"}
        unknown = {file.field for file in files} - file_fields
        if unknown:
            raise BrowserError(f"Unknown file fields. {', '.join(sorted(unknown))}")

    remaining = dict(fields)
    overridden = set(fields)
    pairs = []
    for control in controls:
        name, kind = control.get("name"), _type(control)
        if not name or kind in {"button", "reset", "image", "file"}:
            continue
        if kind == "submit":
            if control is button:
                pairs.append((name, control.get("value", "")))
        elif name in overridden:
            values = remaining.pop(name, None)
            if isinstance(values, str):
                pairs.append((name, values))
            elif isinstance(values, list) and all(isinstance(value, str) for value in values):
                pairs.extend((name, value) for value in values)
            elif values is not None:
                raise ValueError("Form fields must be strings, lists of strings, or null.")
        else:
            pairs.extend((name, value) for value in _default_values(control, kind))
    if remaining:
        raise BrowserError(f"Unknown form fields. {', '.join(remaining)}")

    if method == "POST" and encoding == _MULTIPART:
        return browser.remember(browser.fetch(url, "POST", Multipart(pairs, files or []), form_source=page.url))
    query = urlencode(pairs)
    if method == "GET":
        return browser.open(urlsplit(url)._replace(query=query).geturl())
    return browser.remember(browser.fetch(url, "POST", query.encode("ascii"), _ENCODING, form_source=page.url))
