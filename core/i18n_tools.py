"""Translation helpers that need no gettext tools: extract strings, read .po files, build .mo files."""
import array
import ast
import re
import struct
from pathlib import Path

_TRANS = re.compile(r"""\{%\s*trans\s+(["'])((?:(?!\1).)*)\1""", re.S)
_BLOCK = re.compile(r"\{%\s*blocktrans\b([^%]*)%\}(.*?)\{%\s*endblocktrans\s*%\}", re.S)
_VAR = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_GETTEXT_NAMES = {"_", "gettext", "gettext_lazy"}
SKIP_PARTS = {"migrations", "scripts", ".backups", ".venv", "venv", "__pycache__", "static", "locale"}


def _skip(path):
    return bool(SKIP_PARTS & set(path.parts)) or path.name.startswith("test")


def extract_messages(root):
    # Returns {msgid: [file, ...]} for every translatable string in templates and Python code.
    root = Path(root)
    found = {}

    def add(msgid, where):
        if msgid:
            found.setdefault(msgid, []).append(str(where))

    for path in sorted(root.rglob("*.html")):
        if _skip(path.relative_to(root)):
            continue
        text = path.read_text(encoding="utf-8")
        for match in _TRANS.finditer(text):
            add(match.group(2), path.relative_to(root))
        for match in _BLOCK.finditer(text):
            if re.search(r"(^|\s)count\s+\w+=", match.group(1)) or re.search(r"(^|\s)trimmed(\s|$)", match.group(1)):
                raise ValueError(f"Unsupported blocktrans options in {path}: {match.group(1)}")
            body = match.group(2)
            if "{% plural" in body:
                raise ValueError(f"Plural blocktrans is not supported in {path}")
            body = body.replace("%", "%%")
            add(_VAR.sub(lambda m: f"%({m.group(1)})s", body), path.relative_to(root))
    for path in sorted(root.rglob("*.py")):
        if _skip(path.relative_to(root)):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else None
                if name in _GETTEXT_NAMES:
                    add(node.args[0].value, path.relative_to(root))
    return found


def _unquote(text):
    text = text.strip()
    inner = text[1:-1]
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), inner)


def parse_po(path):
    # Minimal parser for the simple .po files this project uses (no plurals or contexts).
    entries, header = {}, ""
    msgid = msgstr = None
    mode = None

    def flush():
        nonlocal msgid, msgstr
        if msgid is not None:
            if msgid == "":
                nonlocal_header[0] = msgstr or ""
            else:
                entries[msgid] = msgstr or ""
        msgid = msgstr = None

    nonlocal_header = [""]
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("msgid "):
            flush()
            msgid, mode = _unquote(line[6:]), "id"
        elif line.startswith("msgstr "):
            msgstr, mode = _unquote(line[7:]), "str"
        elif line.startswith('"'):
            if mode == "id":
                msgid += _unquote(line)
            elif mode == "str":
                msgstr += _unquote(line)
    flush()
    return entries, nonlocal_header[0]


def _esc(text):
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def write_po(path, lang, entries, plural):
    lines = ['msgid ""', 'msgstr ""', '"Project-Id-Version: PFMS\\n"', '"Content-Type: text/plain; charset=UTF-8\\n"',
             f'"Language: {lang}\\n"', f'"Plural-Forms: {plural}\\n"', ""]
    for msgid, msgstr in entries.items():
        lines += [f'msgid "{_esc(msgid)}"', f'msgstr "{_esc(msgstr)}"', ""]
    Path(path).write_text("\n".join(lines), encoding="utf-8")


def compile_po(po_path, mo_path):
    entries, header = parse_po(po_path)
    entries = {k: v for k, v in entries.items() if v}  # untranslated strings fall back to English
    data = {"": header, **entries}
    keys = sorted(data)
    ids = strs = b""
    offsets = []
    for key in keys:
        kb, vb = key.encode("utf-8"), data[key].encode("utf-8")
        offsets.append((len(ids), len(kb), len(strs), len(vb)))
        ids += kb + b"\0"
        strs += vb + b"\0"
    keystart = 7 * 4 + 16 * len(keys)
    valuestart = keystart + len(ids)
    koffsets, voffsets = [], []
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1 + keystart]
        voffsets += [l2, o2 + valuestart]
    blob = struct.pack("Iiiiiii", 0x950412DE, 0, len(keys), 7 * 4, 7 * 4 + len(keys) * 8, 0, 0)
    blob += array.array("i", koffsets + voffsets).tobytes() + ids + strs
    Path(mo_path).write_bytes(blob)
    return len(entries)


_PLACEHOLDERS = re.compile(r"%\(\w+\)s|%%")


def problems(root, languages=("te", "hi")):
    # Missing, empty or broken translations compared with the strings found in the code.
    root = Path(root)
    wanted = extract_messages(root)
    result = []
    for lang in languages:
        po = root / "locale" / lang / "LC_MESSAGES" / "django.po"
        entries, _header = parse_po(po)
        for msgid in wanted:
            if not entries.get(msgid):
                result.append(f"[{lang}] missing: {msgid[:90]!r}")
            elif sorted(_PLACEHOLDERS.findall(msgid)) != sorted(_PLACEHOLDERS.findall(entries[msgid])):
                result.append(f"[{lang}] placeholder mismatch: {msgid[:90]!r}")
    return result
