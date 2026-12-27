"""Check shipped language files directly, on GitHub or in the Docker image."""

from collections import Counter
import os
from pathlib import Path
import re
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
if not (root / "translation.py").is_file():  # Docker mounts tests separately at /tests.
    root = Path("/app")
sys.path.insert(0, str(root))

from translation import (
    LANGUAGE_NAMES, _load_language_file, available_languages, load_language_file,
    load_translations, normalize_language,
)


def fail(language, message, line=None):
    path = f"translations/{language}.lang"
    if os.environ.get("GITHUB_ACTIONS") == "true":
        position = f",line={line}" if line else ""
        print(f"::error file={path}{position}::{message}")
    location = f"{path}:{line}" if line else path
    raise SystemExit(f"{location}: {message}")


def read_keys(language):
    source = root / "translations" / f"{language}.lang"
    if not source.is_file():
        fail(language, "Restore the missing language file.")
    seen = {}
    for number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            fail(language, "Keep the original key and the first = on this line.", number)
        if key in seen:
            fail(language, f"Duplicate {key}. Edit the existing entry on line {seen[key]}.", number)
        if not value.strip():
            fail(language, f"Add the translation after {key}=.", number)
        seen[key] = number
    return seen


expected = {
    "ar", "cs", "da", "de", "de-ch", "en", "es", "fi", "fr", "it",
    "lb", "nl", "no", "pl", "pt", "ru", "sv", "tr", "uk",
}
assert expected <= LANGUAGE_NAMES.keys()
files = {language: read_keys(language) for language in LANGUAGE_NAMES}
assert LANGUAGE_NAMES.keys() <= set(available_languages())
# Check the raw files first. A typo in the English file must point to English,
# and the German fallback must not hide a missing line in another language.
counts = Counter(key for keys in files.values() for key in keys)
required_keys = {key for key, count in counts.items() if count > 1 and not key.startswith("usage_")}
usage_keys = {key for key in files["de"].keys() | files["en"].keys() if key.startswith("usage_")}
reference_keys = required_keys | usage_keys
guide = (root / "translations" / "README.md").read_text(encoding="utf-8")
for language, seen in files.items():
    for key, number in seen.items():
        if key not in reference_keys:
            fail(language, f"Unknown key {key}. Restore the text before the first =.", number)
    # Reporting texts are still being translated outside English and German.
    required = reference_keys if language in {"de", "en"} else required_keys
    missing = required - seen.keys()
    if missing:
        fail(language, f"Restore missing entries: {', '.join(sorted(missing))}.")
    assert f"/edit/main/translations/{language}.lang)" in guide, language
    assert f"/sprache/{language})" in guide, language
for language in files:
    translations = load_translations(language)
    assert set(translations) == reference_keys, language
    assert translations["language_name"]
assert normalize_language("de-CH") == "de-ch"
assert normalize_language("es-MX") == "es"
assert normalize_language("ar-SA") == "ar"
assert normalize_language("unknown") == "de"

# Repeated lookups reuse parsing; editing an override invalidates its cache.
with tempfile.TemporaryDirectory() as directory:
    source = Path(directory) / 'custom.lang'
    source.write_text('hello=first\n', encoding='utf-8')
    first = load_language_file(source)
    hits = _load_language_file.cache_info().hits
    first['hello'] = 'caller mutation'
    assert load_language_file(source)['hello'] == 'first'
    assert _load_language_file.cache_info().hits == hits + 1
    source.write_text('hello=updated value\n', encoding='utf-8')
    assert load_language_file(source)['hello'] == 'updated value'

print(f"All {len(files)} translation files passed.")
