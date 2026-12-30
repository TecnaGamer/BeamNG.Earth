#!/usr/bin/env python3
"""Validate BeamNG.Earth catalogs and report translation coverage."""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "mod/beamng_earth"
CATALOGS = MOD / "ui/ui-vue/mods/beamngEarth/locales"
KEY = r"[a-z][a-zA-Z0-9]*(?:\.[a-zA-Z0-9]+)+"
TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
# (gameLocales: folder names of the game or its translation mods, not always a language tag: "ru_community")
GAME_FOLDER = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")
GAME_LOCALE = re.compile(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*")
PARAM = re.compile(r"\{([a-zA-Z][a-zA-Z0-9_]*)\}")
# (no space flag: "15 % of" is prose, "%s" / "%5.1f" / "%%" are conversions)
# (positional %1$s and length modifiers %ld, %zu, %hhd included)
PRINTF = re.compile(r"%(?:\d+\$)?[-+#0]*\d*(?:\.\d+)?(?:hh|h|ll|l|L|j|z|t)?[sdiouxXeEfFgGcqaA%]")
# The catalogs' namespaces (a key's first part), listed here and not taken from English: a namespace deleted from every
# catalog must still be recognised where the code names its keys (report() flags an English namespace missing here).
NAMESPACES = frozenset("addons airtraffic bus common enginePatch hud launcher map map3d menu multiplayer navigation profiler "
                       "report restart settings update weather welcome".split())
FORMS = set("zero one two few many other".split())
REQUIRED_FORMS = {
    "cs": {"one", "few", "many", "other"},
    "de": {"one", "other"},
    "en": {"one", "other"},
    "es": {"one", "many", "other"},
    "fr": {"one", "many", "other"},
    "ja": {"other"},
    "ko": {"other"},
    "pl": {"one", "few", "many", "other"},
    "pt": {"one", "many", "other"},
    "ru": {"one", "few", "many", "other"},
    "uk": {"one", "few", "many", "other"},
    "zh": {"other"},
}


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"duplicate key {name!r}")
        result[name] = value
    return result


def read_object(path, issues):
    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        if not isinstance(value, dict):
            raise ValueError("expected an object")
        return value
    except (OSError, ValueError) as error:
        issues.append(f"{path.name}: {error}")
        return {}


def signature(text):
    """The message's placeholders as a multiset (a sorted tuple): its named {name} ones and any printf-style
    conversion (%s, %d, %.1f, %%) a C-format API such as ImGui's would expand. A translation must have exactly
    English's: one missing, extra or repeated is an error (a stray %s beside the right {name} included)."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("expected a non-empty string")
    if re.search(r"[{}]", PARAM.sub("", text)):
        raise ValueError("malformed placeholder")
    return tuple(sorted(PARAM.findall(text) + PRINTF.findall(text)))


def validate(value, locale):
    if isinstance(value, str):
        return ("text", signature(value))
    if not isinstance(value, dict):
        raise ValueError("expected text or a plural object")
    expected_forms = REQUIRED_FORMS.get(locale.split("-")[0].lower())
    if expected_forms is not None and value.keys() != expected_forms:
        raise ValueError(f"invalid plural forms, expected {', '.join(sorted(expected_forms))}")
    if "other" not in value or not value.keys() <= FORMS:
        raise ValueError("invalid plural forms or missing other")
    params = signature(value["other"])
    if "count" not in params or any(signature(text) != params for text in value.values()):
        raise ValueError("all plural forms must have the same placeholders, including {count}")
    return ("plural", params)


# String literals and comments per source language, left to right (a string holding "--" or "//" stays a string).
TOKENS = {
    ".lua": re.compile(r"--\[(=*)\[.*?\]\1\]|--[^\n]*|\[(=*)\[.*?\]\2\]|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", re.S),
    ".js": re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`", re.S),
    # Launcher bindings use ordinary strings. Single quotes can introduce Rust lifetimes.
    ".rs": re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"", re.S),
    ".py": re.compile(r"#[^\n]*|\"\"\"(?:\\.|[^\\])*?\"\"\"|'''(?:\\.|[^\\])*?'''|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'",
                      re.S),
}
# The translation calls (t, i18n.t, notice, translatedNotice, translate, the welcome page's translated, criticalText,
# i18n.critical, i18n.label): their first literal is a key whatever its namespace.
CALL = re.compile(r"\b(?:t|notice|translatedNotice|translate|translated|critical|criticalText|label)\(\s*$")
# Not message keys although catalog-shaped: game route names ("menu.beammp.servers") held in an UPPER_CASE *_ROUTE(S)
# constant, and file names ("report.json").
ROUTE = re.compile(r"\b[A-Z][A-Z0-9_]*ROUTES?\s*=")
FILE_TYPES = set("json lua js mjs vue py png jpg jpeg dds dae txt csv html css md log zip ogg wav exe sh bat cfg ini "
                 "toml yaml yml parquet pmtiles".split())
# Vue: a template's directive values (v-if="...", :title="...", @click="...", #slot="...") and {{ }} are code;
# static attributes and text are not.
VUE_ATTR = re.compile(r"(?<=\s)(?:v-[\w\-:.\[\]]+|[:@#][\w\-:.\[\]]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
MUSTACHE = re.compile(r"\{\{(.*?)\}\}", re.S)
SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.S)


def vue_code(text):
    start, end = text.find("<template"), text.rfind("</template>")
    template = re.sub(r"<!--.*?-->", "", text[start:end], flags=re.S) if 0 <= start < end else ""
    for match in VUE_ATTR.finditer(template):
        yield match.group(1) if match.group(1) is not None else match.group(2)
    for match in MUSTACHE.finditer(template):
        yield match.group(1)
    for match in SCRIPT.finditer(text):
        yield match.group(1)


def template_expressions(body):
    """The ${...} expressions of a template literal's body (quoted strings inside them skipped when counting braces)."""
    i = 0
    while (start := body.find("${", i)) >= 0:
        i, depth = start + 2, 1
        while i < len(body) and depth:
            ch = body[i]
            if ch in "\"'`":
                i += 1
                while i < len(body) and body[i] != ch:
                    i += 2 if body[i] == "\\" else 1
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            i += 1
        yield body[start + 2:i - 1]


def route_spans(text):
    """[start, end) of each UPPER_CASE *_ROUTE(S) constant's value, to the bracket that closes it (or the line's end)."""
    spans = []
    for match in ROUTE.finditer(text):
        i, depth = match.end(), 0
        while i < len(text):
            ch = text[i]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth <= 0:
                    i += 1
                    break
            elif ch == "\n" and depth == 0:
                break
            i += 1
        spans.append((match.start(), i))
    return spans


def key_literals(text, suffix, namespaces, nested=True):
    """(key, code before it on its line) for each message key the source names in code, comments left out: every
    key-shaped string literal whose first part is a catalog namespace (namespaces), whatever holds it (a translation
    call or a wrapper, a settings field name:/desc:/label:, a lookup table's value, a ternary), and any key-shaped
    first literal of a translation call (CALL). Keys built at run time (`map.${x}`, 'a.' .. id) are not seen; their
    full names must appear as literals somewhere, which the unused-key check already demands."""
    if suffix == ".vue":
        for code in vue_code(text):
            yield from key_literals(code, ".js", namespaces, nested)
        return
    routes = route_spans(text)
    for match in TOKENS[".js" if suffix == ".mjs" else suffix].finditer(text):
        token = match.group(0)
        if token[0] not in "\"'`":
            continue
        body = token[3:-3] if token[:3] in ('"""', "'''") else token[1:-1]
        if token[0] == "`" and "${" in body:
            # (the literal parts are text; each ${...} is code: a t() call there is a use)
            for expression in template_expressions(body):
                yield from key_literals(expression, ".js", namespaces, nested)
            continue
        if not re.fullmatch(KEY, body):
            # code held in a string (an app.js sends Lua such as 'i18n.t("hud.altitude.title")' to the game): once
            if nested and ("'" in body or '"' in body):
                yield from key_literals(body.replace("\\'", "'").replace('\\"', '"'), ".js", namespaces, False)
            continue
        before = text[text.rfind("\n", 0, match.start()) + 1:match.start()]
        if CALL.search(before) or (body.split(".")[0] in namespaces and body.rsplit(".", 1)[1] not in FILE_TYPES
                                   and not any(start <= match.start() < end for start, end in routes)):
            yield body, before


def sources():
    roots = [MOD / "ui/ui-vue/mods/beamngEarth", MOD / "lua/ge/extensions/beamngEarth",
             MOD / "lua/ge/extensions/beamngEarth/trafficstyles"]
    paths = [ROOT / "launcher.py", ROOT / "apppaths.py", *MOD.glob("ui/modules/apps/BeamNGEarth*/app.js")]
    native = ROOT / "native/earthfast/src"
    paths.extend(native.glob("launch*.rs"))
    paths.extend(native.glob("launch*/**/*.rs"))
    for root in roots:
        paths.extend(path for path in root.glob("*") if path.suffix in (".js", ".vue", ".lua"))
    return paths


def references(base, namespaces=NAMESPACES):
    """(known, explicit): known, the English keys quoted anywhere in the sources (comments too: a lenient use, for the
    unused-key check); explicit, every key the code names (key_literals), which English must have."""
    namespaces = set(namespaces) | {key.split(".")[0] for key in base}
    quoted = re.compile(r"'(" + KEY + r")'|\"(" + KEY + r")\"|`(" + KEY + r")`")
    known, explicit = set(), set()
    for path in sources():
        text = path.read_text(encoding="utf-8")
        known.update(key for groups in quoted.findall(text) for key in groups if key in base)
        explicit.update(key for key, _ in key_literals(text, path.suffix, namespaces))
    return known, explicit


def host_report(manifest, issues):
    root = MOD / "locales/translations"
    filename = "beamngEarth.translations.json"
    metadata = [read_object(path, issues) for path in MOD.glob("ui/modules/apps/BeamNGEarth*/app.json")]
    actions = read_object(MOD / "lua/ge/extensions/core/input/actions/beamngEarth.json", issues)
    expected = {item.get(field) for item in metadata for field in ("name", "description")}
    expected |= {item.get(field) for item in actions.values() if isinstance(item, dict) for field in ("title", "desc")}
    coverage, seen = {}, set()
    for tag, meta in manifest.items():
        folder = meta.get("gameLocale") if isinstance(meta, dict) else None
        if folder is None:
            continue
        if not isinstance(folder, str) or not GAME_LOCALE.fullmatch(folder) or folder.casefold() in seen:
            issues.append(f"{tag}: invalid or duplicate gameLocale: {folder!r}")
            continue
        seen.add(folder.casefold())
        path = root / folder / filename
        catalog = read_object(path, issues)
        valid = 0
        for key in expected | catalog.keys():
            if not isinstance(key, str) or not key.startswith("beamngEarth.") or key not in expected:
                issues.append(f"{folder}: invalid or unused game-owned message: {key}")
            elif not isinstance(catalog.get(key), str) or not catalog[key].strip():
                issues.append(f"{folder}: incomplete game-owned message: {key}")
            else:
                valid += 1
        coverage[folder] = valid
    for path in root.glob(f"*/{filename}"):
        if path.parent.name not in coverage:
            issues.append(f"unregistered game-owned catalog: {path.parent.name}/{filename}")
    return coverage


def report(directory=CATALOGS, required=(), catalogs=None):
    """catalogs: {tag: messages} read in place of the locale files (in-memory checks, the validator's tests)."""
    issues = []

    def load(tag):
        if catalogs is not None and tag in catalogs:
            return catalogs[tag]
        return read_object(directory / (tag + ".json"), issues)

    manifest = read_object(directory / "catalogs.json", issues)
    # ("partial": true in catalogs.json: a contributed catalog whose missing messages show in English, on purpose)
    partial = {tag for tag, meta in manifest.items() if isinstance(meta, dict) and meta.get("partial") is True}
    if required == "all":
        required = tuple(tag for tag in manifest if tag not in partial)
    if "en" not in manifest:
        issues.append("catalogs.json: English (en) must be registered")
    names = {tag.lower() for tag in manifest}
    seen, games = set(), {}
    for tag, meta in manifest.items():
        if tag.lower() in seen:
            issues.append(f"duplicate locale registration: {tag}")
        seen.add(tag.lower())
        if not TAG.fullmatch(tag) or not isinstance(meta, dict):
            issues.append(f"invalid locale registration: {tag}")
            continue
        if not isinstance(meta.get("name"), str) or not meta["name"].strip() or meta.get("direction") not in ("ltr", "rtl"):
            issues.append(f"{tag}: name and ltr/rtl direction are required")
        if meta.get("partial", True) is not True:
            issues.append(f"{tag}: partial must be true or absent")
        folders = meta.get("gameLocales", [])
        if not isinstance(folders, list):
            issues.append(f"{tag}: gameLocales must be a list")
            folders = []
        for folder in folders:
            if not isinstance(folder, str) or not GAME_FOLDER.fullmatch(folder) or folder.lower() in games:
                issues.append(f"{tag}: invalid or duplicate gameLocales entry: {folder!r}")
            else:
                games[folder.lower()] = tag
        aliases = meta.get("aliases", [])
        if not isinstance(aliases, list):
            issues.append(f"{tag}: aliases must be a list")
            continue
        for alias in aliases:
            if not isinstance(alias, str) or not TAG.fullmatch(alias) or alias.lower() in names:
                issues.append(f"{tag}: invalid or duplicate alias: {alias!r}")
            else:
                names.add(alias.lower())
    registered = {tag for tag in manifest if TAG.fullmatch(tag)} | {"en"}
    files = {path.stem for path in directory.glob("*.json")} - {"catalogs"}
    for tag in sorted(files - registered):
        issues.append(f"unregistered catalog: {tag}.json")
    base = load("en")
    valid_base = {}
    for key, value in base.items():
        try:
            if not re.fullmatch(KEY, key):
                raise ValueError("invalid key")
            valid_base[key] = validate(value, "en")
        except ValueError as error:
            issues.append(f"en/{key}: {error}")
    if not valid_base:
        issues.append("the English catalog is empty or invalid")
    if directory == CATALOGS:
        for namespace in sorted({key.split(".")[0] for key in valid_base} - NAMESPACES):
            issues.append(f"English namespace not in tools/check_locales.py NAMESPACES: {namespace}")
        used, explicit = references(valid_base)
        for key in sorted(explicit - valid_base.keys()):
            issues.append(f"missing English key: {key}")
        for key in sorted(valid_base.keys() - used):
            issues.append(f"unused English key: {key}")
    coverage = {}
    for tag in sorted(registered):
        entries = base if tag == "en" else load(tag)
        valid = set()
        extra = sorted(entries.keys() - base.keys())
        for key in extra:
            issues.append(f"{tag}/{key}: unknown key")
        for key in entries.keys() & valid_base.keys():
            try:
                if validate(entries[key], tag) != valid_base[key]:
                    raise ValueError("type or placeholders differ from English")
                valid.add(key)
            except ValueError as error:
                issues.append(f"{tag}/{key}: {error}")
        missing = sorted(valid_base.keys() - valid)
        total = len(valid_base)
        coverage[tag] = {"translated": len(valid), "total": total, "percent": round(100 * len(valid) / total, 2) if total else 0,
                         "missing": missing, "extra": extra, "partial": tag in partial}
        if tag in partial and not missing:
            issues.append(f"{tag}: marked partial in catalogs.json, but complete")
        if tag in required and missing:
            issues.append(f"{tag}: {len(missing)} required messages missing")
    for tag in sorted(set(required) - registered):
        issues.append(f"{tag}: required locale is not registered")
    host = host_report(manifest, issues) if directory == CATALOGS else {}
    return {"locales": coverage, "game_metadata": host, "issues": sorted(set(issues))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--require", action="append", default=[], metavar="LOCALE",
                        help="fail if this locale is incomplete (repeat for multiple locales)")
    parser.add_argument("--require-all", action="store_true",
                        help="fail if any locale registered in catalogs.json is incomplete, but for those marked "
                             "\"partial\": true there (their missing messages show in English)")
    args = parser.parse_args()
    result = report(required="all" if args.require_all else args.require)
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print("BeamNG.Earth Localization Report")
        for tag, locale in result["locales"].items():
            print(f"{tag}: {locale['percent']:.2f}% ({locale['translated']}/{locale['total']})"
                  + (", partial: the missing ones show in English" if locale["partial"] else ""))
            for key in locale["missing"]:
                print(f"  Missing: {key}")
        for tag, count in result["game_metadata"].items():
            print(f"Game metadata {tag}: {count} messages")
        for issue in result["issues"]:
            print(f"  {issue}")
    return bool(result["issues"])


if __name__ == "__main__":
    sys.exit(main())
