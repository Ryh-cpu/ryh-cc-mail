"""Strang Migrationscenter: IMAP-Bausteine (Quelle und Ziel), Anbieter-Voreinstellungen, Ordnerzuordnung, SSRF-Schutz,
Dublettenschlüssel. Reine Hilfen ohne Datenbank; der Kopierablauf steht in core/ccm/w_migration.py.

Schnittstelle einer Verbindung (echte Klasse ImapConnection; Tests nutzen eine Attrappe mit denselben Methoden):
  list_folders() -> [Folder]                  status(name) -> {"messages", "uidvalidity", "uidnext"}
  select(name) -> {"uidvalidity", "exists"}   (Quelle nur lesend: EXAMINE)
  uids_after(last_uid) -> [uid, ...]          sizes(uids) -> {uid: size}
  fetch_meta(uids) -> [MessageMeta]           fetch_message(uid) -> bytes | None (BODY.PEEK[], setzt kein \\Seen)
  ensure_folder(name)                         append(name, flags, internaldate, data)    (Ziel)
  has_message_id(name, message_id) -> bool    close()
Ordnernamen sind an dieser Schnittstelle immer dekodiert (Unicode); die echte Klasse kodiert/dekodiert modified UTF-7.

Sicherheit (Quelle): Hostname (kein IP-Literal), DNS-Auflösung, ALLE Adressen müssen öffentlich sein (keine privaten,
Loopback-, Link-Local-, CGNAT-/Tailscale-, Metadaten-, Dokumentations- oder Multicast-Bereiche, auch nicht eingebettet in
IPv6), Verbindung zur geprüften Adresse (kein zweites DNS → kein DNS-Rebinding), Zertifikat und Hostname werden geprüft,
nur 993 (TLS) oder 143 mit verpflichtendem STARTTLS. Eine Option „unsicher“ gibt es nicht.

Ehrlich: Die echte IMAP-Anbindung (ImapConnection) ist nur mit aufgezeichneten Serverantworten (Parser) getestet, nicht
gegen echte Server von Google, Microsoft, Zoho oder Dovecot. Der Kopierablauf ist mit Attrappen getestet."""
from __future__ import annotations

import base64
import hashlib
import hmac
import imaplib
import ipaddress
import json
import os
import re
import socket
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timezone

# ===================================================================================================== Fehler
class MigrationError(Exception):
    """code: kurzer Grundcode (nie Serverantworten, Adressen oder Passwörter). retry: später erneut versuchen."""

    def __init__(self, code: str, retry: bool = False):
        super().__init__(code)
        self.code, self.retry = code, retry


class AppendRejected(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ===================================================================================================== Voreinstellungen
MB = 1024 * 1024
DEFAULT_MAX_MESSAGE = 50 * MB
PRESETS: dict[str, dict] = {
    "imap_generic": {"host": None, "hosts": None, "port": 993, "security": "ssl", "auth": ["password"],
                     "daily_bytes": None, "notes": ["imap_generic_ask_provider", "app_password_if_2fa"]},
    "zoho": {"host": "imap.zoho.com", "port": 993, "security": "ssl", "auth": ["password"], "daily_bytes": None,
             "hosts": ["imap.zoho.com", "imap.zoho.eu", "imap.zoho.in", "imap.zoho.com.au", "imap.zoho.jp",
                       "imap.zohocloud.ca", "imap.zoho.sa", "imappro.zoho.com", "imappro.zoho.eu", "imappro.zoho.in",
                       "imappro.zoho.com.au", "imappro.zoho.jp"],
             "notes": ["zoho_enable_imap_access", "zoho_app_password_with_2fa", "zoho_region_host", "zoho_business_imappro"]},
    "google": {"host": "imap.gmail.com", "hosts": ["imap.gmail.com"], "port": 993, "security": "ssl",
               "auth": ["password", "oauth2"], "daily_bytes": 2_400_000_000,
               "notes": ["google_app_password_requires_2sv", "google_workspace_admin_may_block", "google_labels_become_folders",
                         "google_all_mail_archive", "google_daily_download_limit"]},
    "microsoft": {"host": "outlook.office365.com", "hosts": ["outlook.office365.com"], "port": 993, "security": "ssl",
                  "auth": ["oauth2", "password"], "daily_bytes": None,
                  "notes": ["microsoft_basic_auth_disabled", "microsoft_oauth_required", "microsoft_non_mail_folders_skipped"]},
}
OPTION_DEFAULTS = {"exclude_spam": True, "exclude_trash": True, "gmail_all_mail": "archive_unlabeled",
                   "max_message_bytes": DEFAULT_MAX_MESSAGE}


def project_options(raw: dict | None) -> dict:
    o = dict(OPTION_DEFAULTS)
    o.update({k: v for k, v in (raw or {}).items() if k in OPTION_DEFAULTS})
    return o


# ===================================================================================================== SSRF-Schutz
_HOST = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")
BLOCKED_SUFFIXES = ("localhost", "local", "internal", "intranet", "lan", "home", "corp", "home.arpa", "localdomain",
                    "ts.net", "test", "invalid", "example", "onion", "arpa")
ALLOWED_PORTS = {(993, "ssl"), (143, "starttls")}
_BLOCKED = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
    "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",
    "168.63.129.16/32", "100.100.100.200/32",               # Azure WireServer, Alibaba-Metadaten
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8", "100::/64", "2001:db8::/32", "2001::/32",
    "64:ff9b:1::/48", "fd00:ec2::254/128")]
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def ip_allowed(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if a.version == 6:
        if a.ipv4_mapped is not None:
            return ip_allowed(str(a.ipv4_mapped))
        if a in _NAT64:
            return ip_allowed(str(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)))
        if a.sixtofour is not None:
            return ip_allowed(str(a.sixtofour))
        if a.teredo is not None:
            return False
    if any(a.version == n.version and a in n for n in _BLOCKED):
        return False
    return bool(a.is_global)


def norm_host(host) -> str:
    if not isinstance(host, str):
        raise MigrationError("host_invalid")
    h = host.strip().lower().rstrip(".")
    try:
        if any(ord(ch) > 127 for ch in h):
            h = h.encode("idna").decode("ascii")
    except UnicodeError:
        raise MigrationError("host_invalid") from None
    try:
        ipaddress.ip_address(h.strip("[]"))
        raise MigrationError("host_invalid")            # nur Hostnamen (Zertifikatsprüfung braucht den Namen)
    except ValueError:
        pass
    if not (3 <= len(h) <= 253) or not _HOST.match(h):
        raise MigrationError("host_invalid")
    if any(h == s or h.endswith("." + s) for s in BLOCKED_SUFFIXES):
        raise MigrationError("host_blocked")
    return h


def _getaddrinfo(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return []
    out = []
    for i in infos:
        ip = i[4][0]
        if ip not in out:
            out.append(ip)
    return out


RESOLVE = _getaddrinfo        # in Tests ersetzbar


def validate_source(host, port, security) -> tuple[str, list[str]]:
    """-> (normalisierter Host, geprüfte IP-Adressen). MigrationError host_invalid|host_blocked|port_not_allowed|
    host_unresolvable. Alle aufgelösten Adressen müssen öffentlich sein (gemischte Antworten werden abgewiesen)."""
    h = norm_host(host)
    if (port, security) not in ALLOWED_PORTS:
        raise MigrationError("port_not_allowed")
    ips = RESOLVE(h, port)
    if not ips:
        raise MigrationError("host_unresolvable", retry=True)
    if not all(ip_allowed(ip) for ip in ips):
        raise MigrationError("host_blocked")
    return h, ips


# ===================================================================================================== Ordner
@dataclass
class Folder:
    name: str
    delimiter: str | None = "/"
    flags: frozenset = field(default_factory=frozenset)      # klein geschrieben, z. B. "\\sent", "\\noselect"


SPECIAL_FLAGS = {"\\sent": "sent", "\\drafts": "drafts", "\\trash": "trash", "\\junk": "junk", "\\archive": "archive",
                 "\\all": "all", "\\flagged": "flagged", "\\important": "important"}
# Lokalisierte Ordnernamen (Blatt-Name, klein) – en, de, vi und häufige weitere; nur auf oberster Ebene bzw. unter
# [Gmail]/[Google Mail] bzw. dem INBOX-Namensraum ausgewertet (ein Benutzerordner „Projekte/Gesendet“ bleibt normal).
SPECIAL_NAMES: dict[str, set[str]] = {
    "sent": {"sent", "sent mail", "sent items", "sent messages", "gesendet", "gesendete elemente", "gesendete objekte",
             "gesendete nachrichten", "thư đã gửi", "mục đã gửi", "đã gửi", "envoyés", "messages envoyés",
             "éléments envoyés", "enviados", "elementos enviados", "posta inviata", "verzonden items"},
    "drafts": {"drafts", "draft", "entwürfe", "entwurf", "thư nháp", "bản nháp", "brouillons", "borradores", "bozze",
               "concepten"},
    "trash": {"trash", "deleted items", "deleted messages", "bin", "papierkorb", "gelöschte elemente", "gelöschte objekte",
              "thùng rác", "mục đã xóa", "corbeille", "éléments supprimés", "papelera", "elementos eliminados", "cestino",
              "verwijderde items", "prullenbak"},
    "junk": {"spam", "junk", "junk email", "junk e-mail", "junk-e-mail", "bulk mail", "thư rác", "courrier indésirable",
             "correo no deseado", "posta indesiderata", "ongewenste e-mail"},
    "archive": {"archive", "archives", "archiv", "lưu trữ", "archivo", "archivio", "archief"},
}
GMAIL_NAMES: dict[str, set[str]] = {     # nur unter [Gmail]/ bzw. [Google Mail]/
    "all": {"all mail", "alle nachrichten", "tất cả thư", "tous les messages", "todos", "tutti i messaggi"},
    "flagged": {"starred", "markiert", "mit stern", "có gắn dấu sao", "suivis", "destacados", "speciali"},
    "important": {"important", "wichtig", "quan trọng", "importants", "importantes", "importanti"},
}
GMAIL_PREFIXES = ("[gmail]", "[google mail]")
GMAIL_NON_MAIL = {"chats", "chat"}
# Keine Mailordner (Exchange/M365, Zoho): Kalender, Kontakte, Aufgaben, Notizen, Synchronisierungsprobleme, Postausgang …
NON_MAIL = {"calendar", "kalender", "lịch", "contacts", "kontakte", "danh bạ", "tasks", "aufgaben", "tác vụ", "notes",
            "notizen", "ghi chú", "journal", "sync issues", "synchronisierungsprobleme", "conflicts", "konflikte",
            "local failures", "lokale fehler", "server failures", "serverfehler", "conversation history",
            "unterhaltungsverlauf", "lịch sử hội thoại", "rss feeds", "rss-feeds", "rss subscriptions", "rss-abonnements",
            "outbox", "postausgang", "hộp thư đi", "social activity notifications", "yammer root", "externe kontakte",
            "birthdays", "geburtstage"}
TARGET_SPECIAL = {"inbox": "INBOX", "sent": "Sent", "drafts": "Drafts", "trash": "Trash", "junk": "Junk", "archive": "Archive",
                  "all": "Archive"}
_ORDER = {"inbox": 0, "sent": 1, "drafts": 2, "archive": 3, "none": 4, "junk": 5, "trash": 6, "flagged": 7, "important": 7,
          "all": 9}
_BAD_COMPONENT = re.compile(r"[\x00-\x1f\x7f*%/\\\"]")


def _split(name: str, delim: str | None) -> list[str]:
    return name.split(delim) if delim else [name]


def _strip_prefix(parts: list[str], ns_inbox: bool) -> tuple[list[str], str | None]:
    """-> (Teile ohne Anbieter-/Namensraum-Präfix, erkannter Präfix 'gmail'|'inbox'|None)"""
    if len(parts) > 1 and parts[0].lower() in GMAIL_PREFIXES:
        return parts[1:], "gmail"
    if ns_inbox and len(parts) > 1 and parts[0].upper() == "INBOX":
        return parts[1:], "inbox"
    return parts, None


def inbox_namespace(folders: list[Folder]) -> bool:
    """Server mit persönlichem Namensraum „INBOX.“ (alle Ordner unter INBOX, z. B. Courier, ältere Dovecot/cPanel)."""
    others = [f for f in folders if f.name.upper() != "INBOX"]
    if not others:
        return False
    under = [f for f in others if f.delimiter and f.name.upper().startswith("INBOX" + f.delimiter.upper())]
    return len(under) >= 0.8 * len(others)


def classify(f: Folder, ns_inbox: bool = False) -> str:
    if f.name.upper() == "INBOX":
        return "inbox"
    for fl in f.flags:
        if fl in SPECIAL_FLAGS:
            return SPECIAL_FLAGS[fl]
    parts, pre = _strip_prefix(_split(f.name, f.delimiter), ns_inbox)
    if len(parts) != 1:
        return "none"
    leaf = parts[0].strip().lower()
    if pre == "gmail":
        for k, names in GMAIL_NAMES.items():
            if leaf in names:
                return k
    for k, names in SPECIAL_NAMES.items():
        if leaf in names:
            return k
    return "none"


def is_non_mail(f: Folder, ns_inbox: bool = False) -> bool:
    parts, pre = _strip_prefix(_split(f.name, f.delimiter), ns_inbox)
    if pre == "gmail" and len(parts) == 1 and parts[0].strip().lower() in GMAIL_NON_MAIL:
        return True
    return pre != "gmail" and len(parts) >= 1 and parts[0].strip().lower() in NON_MAIL


def sanitize_component(c: str) -> str:
    c = _BAD_COMPONENT.sub("_", c).strip()
    if c in ("", ".", ".."):
        c = "_"
    return c[:100]


def target_name(f: Folder, special: str, ns_inbox: bool = False) -> str:
    if special in TARGET_SPECIAL:
        return TARGET_SPECIAL[special]
    parts, _ = _strip_prefix(_split(f.name, f.delimiter), ns_inbox)
    parts = [sanitize_component(p) for p in parts][:10] or ["_"]
    if parts[0].upper() == "INBOX" and len(parts) == 1:
        return "INBOX"
    if parts[0].upper() == "INBOX":
        parts[0] = "INBOX"
    name = "/".join(parts)
    return name[:1000]


def plan_folders(folders: list[Folder], source_type: str, options: dict) -> list[dict]:
    """Ordnerplan: je Quellordner Sonderfunktion, Zielname, Auswahl, Ausschlussgrund, Dubletten-Bereich, Reihenfolge."""
    o = project_options(options)
    ns = inbox_namespace(folders)
    plan = []
    for f in folders:
        sp = classify(f, ns)
        sel, why, scope = True, None, "folder"
        if "\\noselect" in f.flags or "\\nonexistent" in f.flags:
            sel, why = False, "not_selectable"
        elif is_non_mail(f, ns):
            sel, why = False, "non_mail_folder"
        elif sp in ("flagged", "important"):
            sel, why = False, "virtual_folder"
        elif sp == "all":
            if source_type == "google" and o["gmail_all_mail"] == "archive_unlabeled":
                scope = "global"                      # nur Nachrichten ohne anderes Label → „Archive“
            else:
                sel, why = False, "all_mail_excluded" if source_type == "google" else "virtual_folder"
        elif sp == "junk" and o["exclude_spam"]:
            sel, why = False, "spam_excluded"
        elif sp == "trash" and o["exclude_trash"]:
            sel, why = False, "trash_excluded"
        plan.append({"source_name": f.name, "delimiter": f.delimiter, "special_use": sp,
                     "target_name": target_name(f, sp, ns), "selected": sel, "exclude_reason": why, "dedupe_scope": scope,
                     "_order": (_ORDER.get(sp, 4), f.name.lower())})
    plan.sort(key=lambda p: p.pop("_order"))
    for i, p in enumerate(plan):
        p["position"] = i
    return plan


def resolve_target_folder(target_folders: list[Folder], planned: str, special: str) -> str:
    """Sonderordner des Ziels über SPECIAL-USE finden (Dovecot/Mailcow), sonst den geplanten Namen verwenden."""
    want = {"sent": "\\sent", "drafts": "\\drafts", "trash": "\\trash", "junk": "\\junk", "archive": "\\archive",
            "all": "\\archive"}.get(special)
    if want and planned == TARGET_SPECIAL.get(special):
        for f in target_folders:
            if want in f.flags:
                return f.name
    return planned


# ===================================================================================================== Nachrichten
@dataclass
class MessageMeta:
    uid: int
    size: int
    flags: tuple = ()
    internaldate: datetime | None = None
    header: bytes = b""          # nur MESSAGE-ID/DATE/SUBJECT – wird nie gespeichert, nur gehasht


_MSGID = re.compile(rb"(?im)^message-id:[ \t]*(<[^<>\s]{1,500}>)")
_ATOM = re.compile(r"^[A-Za-z0-9$_.\-]{1,64}$")
SYSTEM_FLAGS = {"\\seen": "\\Seen", "\\answered": "\\Answered", "\\flagged": "\\Flagged", "\\draft": "\\Draft"}


def parse_message_id(header: bytes) -> str | None:
    unfolded = re.sub(rb"\r?\n[ \t]+", b" ", header or b"")
    m = _MSGID.search(unfolded)
    return m.group(1).decode("ascii", "replace").lower() if m else None


def message_key(m: MessageMeta) -> bytes:
    """Message-ID + Größe + Datum (INTERNALDATE, UTC); ohne Message-ID zusätzlich ein Hash der Kopfzeilen."""
    d = m.internaldate.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S") if m.internaldate else ""
    mid = parse_message_id(m.header)
    if mid:
        return f"mid|{mid}|{m.size}|{d}".encode()
    return f"nomid|{m.size}|{d}|".encode() + hashlib.sha256(m.header or b"").digest()


def dedupe_hash(salt: bytes, scope: str, key: bytes) -> bytes:
    """HMAC je Job: Hashes verschiedener Jobs/Organisationen sind nicht vergleichbar; gespeichert wird nur dieser Wert."""
    return hmac.new(bytes(salt), scope.encode("utf-8") + b"\x00" + key, hashlib.sha256).digest()


def clean_flags(flags) -> list[str]:
    out = []
    for f in flags or ():
        low = f.lower()
        if low in SYSTEM_FLAGS:
            v = SYSTEM_FLAGS[low]
        elif not f.startswith("\\") and _ATOM.match(f):
            v = f
        else:
            continue                                   # \Recent, \Deleted, unbekannte Systemflags
        if v not in out:
            out.append(v)
    return out[:20]


def is_deleted(flags) -> bool:
    return any(f.lower() == "\\deleted" for f in flags or ())


# ===================================================================================================== Modified UTF-7 (RFC 3501)
def mutf7_encode(s: str) -> str:
    out, buf = [], []

    def flush():
        if buf:
            b = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(b).decode().rstrip("=").replace("/", ",") + "-")
            buf.clear()
    for ch in s:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def mutf7_decode(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        ch = s[i]
        if ch == "&":
            j = s.find("-", i)
            if j < 0:
                raise ValueError("mutf7")
            if j == i + 1:
                out.append("&")
            else:
                b64 = s[i + 1:j].replace(",", "/")
                out.append(base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-16-be"))
            i = j + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def quote_mailbox(name: str) -> str:
    enc = mutf7_encode(name)
    return '"' + enc.replace("\\", "\\\\").replace('"', '\\"') + '"'


# ===================================================================================================== Antwort-Parser (rein)
_LIST = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)?"|NIL)\s+(?P<name>.*)$', re.I | re.S)


def _unquote(b: bytes) -> bytes:
    b = b.strip()
    if len(b) >= 2 and b[:1] == b'"' and b[-1:] == b'"':
        return re.sub(rb"\\(.)", rb"\1", b[1:-1])
    return b


def _decode_name(raw: bytes) -> str:
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        txt = raw.decode("latin-1")
    try:
        return mutf7_decode(txt) if txt.isascii() else txt
    except (ValueError, UnicodeDecodeError):
        return txt


def parse_list(data: list) -> list[Folder]:
    out = []
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple):                   # Name als Literal: (b'(\\Flags) "/" {n}', b'Name')
            head, lit = item[0], item[1]
            m = _LIST.match(head.rsplit(b"{", 1)[0].rstrip() + b" X")
            if not m:
                continue
            name_raw = lit
        else:
            m = _LIST.match(item)
            if not m:
                continue
            name_raw = _unquote(m.group("name"))
        flags = frozenset(x.lower() for x in m.group("flags").decode("ascii", "replace").split())
        d = m.group("delim")
        delim = None if d.upper() == b"NIL" else (_unquote(d).decode("ascii", "replace") or None)
        out.append(Folder(_decode_name(name_raw), delim, flags))
    return out


def parse_status(data: list) -> dict:
    txt = b" ".join(x if isinstance(x, bytes) else b" ".join(x) for x in (data or []) if x)
    m = re.search(rb"\(([^()]*)\)\s*$", txt)
    out = {}
    if m:
        toks = m.group(1).split()
        for k, v in zip(toks[::2], toks[1::2]):
            if v.isdigit():
                out[k.decode().lower()] = int(v)
    return out


_FETCH_START = re.compile(rb"^\s*\d+\s+\(")
_INTERNALDATE = re.compile(rb'INTERNALDATE\s+"([^"]+)"', re.I)


def _parse_internaldate(s: bytes) -> datetime | None:
    try:
        return datetime.strptime(s.decode("ascii").strip(), "%d-%b-%Y %H:%M:%S %z")
    except ValueError:
        return None


def _fetch_groups(data: list) -> list[tuple[bytes, bytes | None]]:
    """FETCH-Antwort in (Metadaten-Text, Literal) je Nachricht zerlegen (Reihenfolge der Elemente beliebig)."""
    groups: list[list] = []
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple):
            groups.append([item[0], item[1]])
        elif _FETCH_START.match(item) or not groups:
            groups.append([item, None])
        else:
            groups[-1][0] = groups[-1][0] + b" " + item
    return [(g[0], g[1]) for g in groups]


def parse_fetch_meta(data: list) -> list[MessageMeta]:
    out = []
    for text, lit in _fetch_groups(data):
        uid = re.search(rb"\bUID\s+(\d+)", text, re.I)
        size = re.search(rb"\bRFC822\.SIZE\s+(\d+)", text, re.I)
        if not uid:
            continue
        flags = re.search(rb"\bFLAGS\s+\(([^)]*)\)", text, re.I)
        idate = _INTERNALDATE.search(text)
        out.append(MessageMeta(uid=int(uid.group(1)), size=int(size.group(1)) if size else 0,
                               flags=tuple(flags.group(1).decode("ascii", "replace").split()) if flags else (),
                               internaldate=_parse_internaldate(idate.group(1)) if idate else None,
                               header=lit if isinstance(lit, bytes) and "BODY[" in text.decode("ascii", "replace").upper()
                               else b""))
    return out


def parse_fetch_body(data: list) -> dict[int, bytes]:
    out = {}
    for text, lit in _fetch_groups(data):
        uid = re.search(rb"\bUID\s+(\d+)", text, re.I)
        if uid and isinstance(lit, bytes):
            out[int(uid.group(1))] = lit
    return out


def parse_search(data: list) -> list[int]:
    out = []
    for item in data or []:
        if isinstance(item, bytes):
            out += [int(x) for x in item.split() if x.isdigit()]
    return sorted(set(out))


def _resp_code(data: list) -> str:
    txt = b" ".join(x for x in (data or []) if isinstance(x, bytes)).upper()
    m = re.search(rb"\[([A-Z-]+)", txt)
    return m.group(1).decode() if m else ""


# ===================================================================================================== Echte Verbindung
TIMEOUT = float(os.environ.get("CCM_MIGRATION_TIMEOUT", "60"))
UID_CHUNK = 500


class _PinnedIMAP4(imaplib.IMAP4):
    """IMAP4 zu einer bereits geprüften IP-Adresse; TLS mit SNI und Hostname-Prüfung gegen den angegebenen Namen."""

    def __init__(self, host: str, port: int, ip: str, timeout: float, ctx: ssl.SSLContext, implicit_tls: bool):
        self._pin_ip, self._ctx, self._implicit = ip, ctx, implicit_tls
        super().__init__(host, port, timeout)

    def _create_socket(self, timeout):
        sock = socket.create_connection((self._pin_ip, self.port), timeout)
        if self._implicit:
            return self._ctx.wrap_socket(sock, server_hostname=self.host)
        return sock


def _tls_context(verify: bool = True) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if not verify:                                    # nur Ziel im privaten Netz, nie für Quellen
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


class ImapConnection:
    """Dünne Hülle um imaplib mit Fehlercodes ohne Inhalte. side: 'source' | 'target'."""

    def __init__(self, imap: imaplib.IMAP4, side: str):
        self.imap, self.side = imap, side

    def _err(self, e: BaseException) -> MigrationError:
        if isinstance(e, (socket.timeout, TimeoutError)):
            return MigrationError(f"{self.side}_timeout", retry=True)
        if isinstance(e, (imaplib.IMAP4.abort, OSError, EOFError)):
            return MigrationError(f"{self.side}_connection_lost", retry=True)
        return MigrationError(f"{self.side}_protocol_error", retry=True)

    def _call(self, fn, *args):
        try:
            typ, data = fn(*args)
        except (imaplib.IMAP4.error, OSError, EOFError) as e:
            raise self._err(e) from None
        return typ, data

    def list_folders(self) -> list[Folder]:
        typ, data = self._call(self.imap.list, '""', "*")
        if typ != "OK":
            raise MigrationError(f"{self.side}_protocol_error", retry=True)
        return parse_list(data)

    def status(self, name: str) -> dict:
        typ, data = self._call(self.imap.status, quote_mailbox(name), "(MESSAGES UIDVALIDITY UIDNEXT)")
        if typ != "OK":
            raise MigrationError("folder_unavailable")
        return parse_status(data)

    def select(self, name: str) -> dict:
        typ, data = self._call(self.imap.select, quote_mailbox(name), True)
        if typ != "OK":
            raise MigrationError("folder_unavailable")
        uv = self.imap.untagged_responses.get("UIDVALIDITY") or []
        exists = int(data[0]) if data and data[0] and data[0].isdigit() else 0
        uidvalidity = int(uv[-1]) if uv and uv[-1].isdigit() else self.status(name).get("uidvalidity", 0)
        return {"uidvalidity": uidvalidity, "exists": exists}

    def uids_after(self, last_uid: int) -> list[int]:
        typ, data = self._call(self.imap.uid, "SEARCH", "UID", f"{int(last_uid) + 1}:*")
        if typ != "OK":
            raise MigrationError(f"{self.side}_protocol_error", retry=True)
        return [u for u in parse_search(data) if u > last_uid]   # „n:*“ liefert immer mindestens die letzte UID

    def sizes(self, uids: list[int]) -> dict[int, int]:
        out = {}
        for i in range(0, len(uids), UID_CHUNK):
            part = ",".join(str(u) for u in uids[i:i + UID_CHUNK])
            typ, data = self._call(self.imap.uid, "FETCH", part, "(UID RFC822.SIZE)")
            if typ != "OK":
                raise MigrationError(f"{self.side}_protocol_error", retry=True)
            out.update({m.uid: m.size for m in parse_fetch_meta(data)})
        return out

    def fetch_meta(self, uids: list[int]) -> list[MessageMeta]:
        if not uids:
            return []
        typ, data = self._call(self.imap.uid, "FETCH", ",".join(str(u) for u in uids),
                               "(UID RFC822.SIZE FLAGS INTERNALDATE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID DATE SUBJECT)])")
        if typ != "OK":
            raise MigrationError(f"{self.side}_protocol_error", retry=True)
        return sorted(parse_fetch_meta(data), key=lambda m: m.uid)

    def fetch_message(self, uid: int) -> bytes | None:
        typ, data = self._call(self.imap.uid, "FETCH", str(int(uid)), "(UID BODY.PEEK[])")
        if typ != "OK":
            raise MigrationError(f"{self.side}_protocol_error", retry=True)
        return parse_fetch_body(data).get(int(uid))

    def ensure_folder(self, name: str):
        if name.upper() == "INBOX":
            return
        if any(f.name == name for f in self.list_folders()):
            return
        typ, data = self._call(self.imap.create, quote_mailbox(name))
        if typ != "OK" and _resp_code(data) != "ALREADYEXISTS":
            raise MigrationError("target_folder_create_failed")
        self._call(self.imap.subscribe, quote_mailbox(name))

    def append(self, name: str, flags: list[str], internaldate: datetime | None, data: bytes):
        when = imaplib.Time2Internaldate(internaldate) if internaldate else None
        typ, resp = self._call(self.imap.append, quote_mailbox(name), "(" + " ".join(flags) + ")" if flags else None, when, data)
        if typ != "OK":
            code = _resp_code(resp)
            if code == "OVERQUOTA":
                raise MigrationError("target_quota_exceeded")
            if code in ("TOOBIG", "LIMIT"):
                raise AppendRejected("target_rejected_too_large")
            raise AppendRejected("target_rejected")

    def has_message_id(self, name: str, message_id: str) -> bool:
        if not message_id or not re.match(r"^<[!-~]{1,500}>$", message_id) or '"' in message_id or "\\" in message_id:
            return False
        self.select(name)
        typ, data = self._call(self.imap.uid, "SEARCH", "HEADER", "Message-ID", f'"{message_id}"')
        return typ == "OK" and bool(parse_search(data))

    def close(self):
        try:
            self.imap.logout()
        except Exception:  # noqa: BLE001
            pass


# OAuth2 für Google (Gmail/Workspace) und Microsoft (Exchange Online, Outlook.com), ab 2.13.0. Zugangsdaten der eigenen
# OAuth-Anwendung nur aus der Umgebung (Betreiber, docs/INBETRIEBNAHME.md). Ohne sie: 'oauth_not_configured'.
OAUTH = {
    "google": {"auth": "https://accounts.google.com/o/oauth2/v2/auth", "token": "https://oauth2.googleapis.com/token",
               "scope": "https://mail.google.com/ openid email", "id": "CCM_MIGRATION_GOOGLE_CLIENT_ID",
               "secret": "CCM_MIGRATION_GOOGLE_CLIENT_SECRET", "extra": {"access_type": "offline", "prompt": "consent"}},
    "microsoft": {"auth": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
                  "token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
                  "scope": "https://outlook.office.com/IMAP.AccessAsUser.All offline_access openid email",
                  "id": "CCM_MIGRATION_MS_CLIENT_ID", "secret": "CCM_MIGRATION_MS_CLIENT_SECRET",
                  "extra": {"prompt": "select_account"}},
}
OAUTH_TRANSPORT = None          # Tests: httpx.MockTransport


def oauth_configured(source_type: str) -> bool:
    o = OAUTH.get(source_type)
    return bool(o and os.environ.get(o["id"]) and os.environ.get(o["secret"]))


def _oauth_url(source_type: str, kind: str) -> str:
    return OAUTH[source_type][kind].replace("{tenant}", os.environ.get("CCM_MIGRATION_MS_TENANT", "common"))


def oauth_authorize_url(source_type: str, state: str, challenge: str, redirect_uri: str, login_hint: str | None) -> str:
    from urllib.parse import urlencode
    o = OAUTH[source_type]
    q = {"client_id": os.environ[o["id"]], "redirect_uri": redirect_uri, "response_type": "code", "scope": o["scope"],
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256", **o["extra"]}
    if login_hint:
        q["login_hint"] = login_hint
    return f"{_oauth_url(source_type, 'auth')}?{urlencode(q)}"


def _oauth_token(source_type: str, data: dict) -> dict:
    import httpx
    o = OAUTH[source_type]
    body = {"client_id": os.environ[o["id"]], "client_secret": os.environ[o["secret"]], **data}
    try:
        with httpx.Client(transport=OAUTH_TRANSPORT, timeout=20) as cl:
            r = cl.post(_oauth_url(source_type, "token"), data=body, headers={"Accept": "application/json"})
    except httpx.HTTPError:
        raise MigrationError("oauth_provider_unreachable", retry=True) from None
    if r.status_code != 200:
        raise MigrationError("oauth_token_rejected")                    # bewusst ohne Antworttext (kann Hinweise enthalten)
    try:
        return r.json()
    except ValueError:
        raise MigrationError("oauth_token_rejected") from None


def oauth_exchange(source_type: str, code: str, verifier: str, redirect_uri: str) -> tuple[str, str | None]:
    """Code → (refresh_token, E-Mail aus dem id_token). Das id_token kommt direkt vom Token-Endpunkt (TLS), daher keine
    Signaturprüfung nötig; es dient nur dem Abgleich mit dem Quellkonto."""
    import base64
    d = _oauth_token(source_type, {"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                                   "redirect_uri": redirect_uri})
    rt = d.get("refresh_token")
    if not isinstance(rt, str) or not rt:
        raise MigrationError("oauth_no_refresh_token")
    email = None
    idt = d.get("id_token")
    if isinstance(idt, str) and idt.count(".") == 2:
        try:
            p = idt.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
            email = claims.get("email") or claims.get("preferred_username")
        except (ValueError, TypeError):
            email = None
    return rt, (email.strip().lower() if isinstance(email, str) else None)


def oauth_access_token(source_type: str, refresh_token: str) -> str:
    d = _oauth_token(source_type, {"grant_type": "refresh_token", "refresh_token": refresh_token})
    at = d.get("access_token")
    if not isinstance(at, str) or not at:
        raise MigrationError("oauth_token_rejected")
    return at


def xoauth2(user: str, token: str) -> bytes:
    """SASL XOAUTH2 (für den späteren OAuth2-Weg): imap.authenticate('XOAUTH2', lambda _: xoauth2(u, t))."""
    return f"user={user}\x01auth=Bearer {token}\x01\x01".encode()


def connect_source(project: dict, username: str, secret: str) -> ImapConnection:
    """Verbindung zur Quelle (SSRF-geprüft, IP fest, TLS geprüft, STARTTLS Pflicht auf 143). secret wird nur an LOGIN
    übergeben; der Aufrufer verwirft die Referenz direkt danach."""
    if project.get("auth_method") == "oauth2" and not oauth_configured(project.get("source_type", "")):
        raise MigrationError("oauth_not_configured")
    host, ips = validate_source(project["host"], int(project["port"]), project["security"])
    ctx = _tls_context(True)
    imap, last = None, "source_unreachable"
    for ip in ips[:4]:
        try:
            imap = _PinnedIMAP4(host, int(project["port"]), ip, TIMEOUT, ctx, project["security"] == "ssl")
            break
        except ssl.SSLCertVerificationError:
            raise MigrationError("source_tls_failed") from None
        except (socket.timeout, TimeoutError):
            last = "source_timeout"
        except (OSError, imaplib.IMAP4.error):
            last = "source_unreachable"
    if imap is None:
        raise MigrationError(last, retry=True)
    try:
        if project["security"] == "starttls":
            if "STARTTLS" not in imap.capabilities:
                raise MigrationError("starttls_unavailable")
            imap.starttls(ctx)
        if project.get("auth_method") == "oauth2":
            imap.authenticate("XOAUTH2", lambda _: xoauth2(username, secret))
        else:
            imap.login(username, secret)
    except MigrationError:
        _quiet_logout(imap)
        raise
    except ssl.SSLError:
        _quiet_logout(imap)
        raise MigrationError("source_tls_failed") from None
    except imaplib.IMAP4.error:
        _quiet_logout(imap)
        raise MigrationError("source_auth_failed") from None
    except (OSError, EOFError):
        _quiet_logout(imap)
        raise MigrationError("source_connection_lost", retry=True) from None
    return ImapConnection(imap, "source")


def _quiet_logout(imap):
    try:
        imap.shutdown()
    except Exception:  # noqa: BLE001
        pass


def target_configured() -> bool:
    return all(os.environ.get(k) for k in ("CCM_IMAP_HOST", "CCM_IMAP_MASTER_USER", "CCM_IMAP_MASTER_PASS"))


def target_announced() -> bool:
    """Für die API (ohne Master-Passwort im API-Container): Ziel-IMAP ist eingerichtet, sobald Host und Master-Benutzer gesetzt
    sind. Der Worker prüft zusätzlich das Passwort (target_configured) und lässt Jobs sonst in target_pending_infrastructure."""
    return all(os.environ.get(k) for k in ("CCM_IMAP_HOST", "CCM_IMAP_MASTER_USER"))


def connect_target(address: str) -> ImapConnection:
    """Ziel-Postfach über den Dovecot-Master-Benutzer (nur privates Netz): Benutzer '<adresse>*<master>'."""
    if not target_configured():
        raise MigrationError("target_pending_infrastructure", retry=True)
    host, port = os.environ["CCM_IMAP_HOST"], int(os.environ.get("CCM_IMAP_PORT", "993"))
    ctx = _tls_context(os.environ.get("CCM_IMAP_TLS_VERIFY", "1") != "0")
    sep = os.environ.get("CCM_IMAP_MASTER_SEPARATOR", "*")
    try:
        imap = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=TIMEOUT)
    except ssl.SSLError:
        raise MigrationError("target_tls_failed", retry=True) from None
    except (OSError, imaplib.IMAP4.error):
        raise MigrationError("target_unreachable", retry=True) from None
    try:
        imap.login(f"{address}{sep}{os.environ['CCM_IMAP_MASTER_USER']}", os.environ["CCM_IMAP_MASTER_PASS"])
    except imaplib.IMAP4.error:
        _quiet_logout(imap)
        raise MigrationError("target_auth_failed", retry=True) from None
    except (OSError, EOFError):
        _quiet_logout(imap)
        raise MigrationError("target_connection_lost", retry=True) from None
    return ImapConnection(imap, "target")
