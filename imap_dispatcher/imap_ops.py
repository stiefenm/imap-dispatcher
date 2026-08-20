from __future__ import annotations

import logging
from datetime import date

import html2text
from imapclient import IMAPClient

log = logging.getLogger(__name__)


def select_inbox(client: IMAPClient, inbox: str) -> int:
    """Select folder and return UIDVALIDITY."""
    select_info = client.select_folder(inbox)
    return select_info[b"UIDVALIDITY"]


def search_all(client: IMAPClient) -> list[int]:
    """Return all UIDs in the current folder."""
    return client.search(["ALL"])


def get_existing_folders(client: IMAPClient) -> set[str]:
    """Return all existing IMAP folder names."""
    return {f[2] for f in client.list_folders()}


def fetch_new_envelopes(
    client: IMAPClient, last_uid: int
) -> tuple[list[int], dict]:
    """Fetch new envelopes starting from last_uid+1.

    Returns (uid_list, response_dict). Server quirk: UIDs <= last_uid
    are filtered out.
    """
    message_uids = client.search(["UID", f"{last_uid + 1}:*"])
    message_uids = [uid for uid in message_uids if uid > last_uid]
    if not message_uids:
        return ([], {})
    response = client.fetch(message_uids, ["ENVELOPE"])
    return (message_uids, response)


# German stop words for keyword extraction from (typically German-language)
# email bodies. Kept in German by design — this is domain data used to filter
# noise words from mail content, not user-facing text (out of scope for
# I18N-01, same "opaque data" carve-out as rule/folder names, D-12).
_STOP_WORDS = frozenset(
    "der die das ein eine einer eines einem einen und oder aber auch"
    " ist sind war were wird werden hat haben wird wurde nicht mehr"
    " sich sie ihr ihre ihren ihrem von mit dem den des fuer auf aus"
    " bei nach noch wie kann wenn wir uns dein deine deinen deinem"
    " unser unsere zum zur hier dort alle alle dieser diese dieses"
    " kann kein keine keinen keinem schon sehr viel über unter"
    " durch ohne dass daher damit davon dazu dann weil"
    " bitte gerne jetzt heute morgen gleich".split()
)


def _extract_keywords(raw_body: str, max_keywords: int = 8) -> str:
    """Extract the most relevant keywords from an HTML/text body snippet."""
    import re
    text = re.sub(r"<style[^>]*>.*?</style>", " ", raw_body, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<head[^>]*>.*?</head>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\{[^}]*\}", " ", text)
    text = re.sub(r"&\w+;", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[^\w\säöüÄÖÜß\-]", " ", text)
    tokens = text.lower().split()
    seen = set()
    keywords = []
    for token in tokens:
        if len(token) < 4 or len(token) > 20:
            continue
        if token in _STOP_WORDS:
            continue
        if token.isdigit():
            continue
        if any(c.isdigit() for c in token):
            continue
        if token.startswith("---") or token.startswith("mso"):
            continue
        if "-" in token and any(x in token for x in ("hide", "decoration", "align", "size", "family", "weight")):
            continue
        if "_" in token or token.startswith("x-"):
            continue
        if token in ("content", "type", "charset", "encoding", "transfer",
                     "text", "plain", "html", "width", "height", "style",
                     "border", "padding", "margin", "color", "font",
                     "table", "align", "nbsp", "mailto", "http", "href",
                     "target", "browser", "ansehen", "webversion", "mimepart",
                     "display", "none", "block", "inline", "auto", "solid",
                     "content-type", "quoted-printable", "multipart",
                     "hallo", "guten", "vielen", "dank", "freundlichen",
                     "hide-on-desktop", "turl", "dynamics", "test",
                     "meta", "name", "viewport", "initial-scale", "device",
                     "nound", "erline", "dich", "deiner", "angab",
                     "image", "images", "photo", "link", "click",
                     "email", "mail", "header", "footer", "body",
                     "arial", "helvetica", "sans-serif", "verdana",
                     "class", "span", "cell", "center", "left", "right",
                     "important", "normal", "hidden", "visible",
                     "https", "www", "unsubscribe", "abmelden"):
            continue
        if token in seen:
            continue
        seen.add(token)
        keywords.append(token)
        if len(keywords) >= max_keywords:
            break
    return ", ".join(keywords)


def _find_text_part(structure, prefix="") -> tuple[str | None, str | None]:
    """Search BODYSTRUCTURE for text/plain (preferred) or text/html (fallback).

    Returns (part_number, content_type), e.g. ("1", "plain") or ("2", "html").
    """
    if isinstance(structure, list):
        for i, part in enumerate(structure, 1):
            part_num = f"{prefix}{i}" if prefix else str(i)
            if isinstance(part, list):
                result = _find_text_part(part, f"{part_num}.")
                if result[0]:
                    return result
        return (None, None)

    if not hasattr(structure, '__getitem__'):
        return (None, None)

    return (None, None)


def _parse_bodystructure(structure) -> tuple[str | None, str | None]:
    """Find the text/plain or text/html part from the BODYSTRUCTURE response.

    Returns (part_number, content_type).
    """
    plain_part = None
    html_part = None

    if isinstance(structure, (list, tuple)):
        if (len(structure) >= 2
                and isinstance(structure[0], bytes)
                and structure[0].lower() == b"text"):
            subtype = structure[1].decode("utf-8", errors="replace").lower() if isinstance(structure[1], bytes) else str(structure[1]).lower()
            if subtype == "plain":
                return ("1", "plain")
            elif subtype == "html":
                return ("1", "html")

        for i, part in enumerate(structure):
            if isinstance(part, (list, tuple)) and len(part) >= 2 and isinstance(part[0], bytes):
                subtype = part[1].decode("utf-8", errors="replace").lower() if isinstance(part[1], bytes) else str(part[1]).lower()
                part_num = str(i + 1)
                if part[0].lower() == b"text":
                    if subtype == "plain" and plain_part is None:
                        plain_part = (part_num, "plain")
                    elif subtype == "html" and html_part is None:
                        html_part = (part_num, "html")

    if plain_part:
        return plain_part
    if html_part:
        return html_part
    return ("1", None)


def fetch_body_context(client: IMAPClient, uid: int) -> tuple[bool, str]:
    """Fetch the List-Unsubscribe header and body keywords for a single UID.

    Strategy: read BODYSTRUCTURE, prefer text/plain, fall back to text/html
    (converted via html2text). Extract keywords.

    Returns (has_unsubscribe, keywords_string). Best-effort.
    """
    try:
        resp = client.fetch(
            [uid],
            ["BODY.PEEK[HEADER.FIELDS (List-Unsubscribe)]", "BODYSTRUCTURE"],
        )
    except Exception:
        return (False, "")

    data = resp.get(uid, {})
    has_unsubscribe = False
    structure = None

    for key, value in data.items():
        key_str = key.decode("utf-8", errors="replace") if isinstance(key, bytes) else str(key)
        key_upper = key_str.upper()
        if "LIST-UNSUBSCRIBE" in key_upper and value and value.strip():
            has_unsubscribe = True
        elif "BODYSTRUCTURE" in key_upper:
            structure = value

    if structure is None:
        return (has_unsubscribe, "")

    part_num, content_type = _parse_bodystructure(structure)
    if part_num is None:
        return (has_unsubscribe, "")

    try:
        part_resp = client.fetch(
            [uid], [f"BODY.PEEK[{part_num}]<0.1000>"]
        )
    except Exception:
        return (has_unsubscribe, "")

    part_data = part_resp.get(uid, {})
    raw_body = ""
    for key, value in part_data.items():
        key_str = key.decode("utf-8", errors="replace") if isinstance(key, bytes) else str(key)
        if f"BODY[{part_num}]" in key_str and value:
            raw_body = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value)
            break

    if not raw_body:
        return (has_unsubscribe, "")

    if content_type == "html":
        h = html2text.HTML2Text()
        h.ignore_links = True
        h.ignore_images = True
        h.ignore_emphasis = True
        h.body_width = 0
        raw_body = h.handle(raw_body)

    keywords = _extract_keywords(raw_body)
    return (has_unsubscribe, keywords)


def list_recent_message_ids(client: IMAPClient, folder: str, since: date) -> set[str]:
    """Return all Message-IDs in the folder since `since` (cheap presence check, Phase 10 Pitfall 2)."""
    client.select_folder(folder)
    uids = client.search(["SINCE", since])
    if not uids:
        return set()
    response = client.fetch(uids, ["ENVELOPE"])
    ids: set[str] = set()
    for data in response.values():
        mid = data[b"ENVELOPE"].message_id
        if mid:
            ids.add(" ".join(mid.decode("utf-8", errors="replace").split()))
    return ids


def find_message_across_folders(
    client: IMAPClient, folders: set[str], message_id: str
) -> str | None:
    """Search folder-by-folder for a Message-ID (D-05). Returns the folder name or None."""
    sanitized = " ".join(message_id.split())
    for folder in folders:
        client.select_folder(folder)
        uids = client.search(["HEADER", "Message-ID", sanitized])
        if uids:
            return folder
    return None


def move_messages(
    client: IMAPClient, uids: list[int], target_folder: str
) -> None:
    """Move UIDs to the target folder via IMAP MOVE."""
    client.move(uids, target_folder)
    log.info("Moved %d message(s) to '%s'.", len(uids), target_folder)
