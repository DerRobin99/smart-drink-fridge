"""Ensure every shipped language is complete and regional codes work."""

from pathlib import Path
import sys

sys.path.insert(0, "/app")

from translation import available_languages, load_translations, normalize_language


expected = {
    "ar", "cs", "da", "de", "de-ch", "en", "es", "fi", "fr", "it",
    "lb", "nl", "no", "pl", "pt", "ru", "sv", "tr", "uk",
}
available = set(available_languages())
assert expected <= available, expected - available
reference_keys = set(load_translations("en"))
for language in expected:
    source = Path(__file__).resolve().parents[1] / "translations" / f"{language}.lang"
    if not source.exists():
        source = Path("/app/translations") / source.name
    seen = {}
    for number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        assert key not in seen, f"{source}:{number}: duplicate {key} (first at {seen.get(key)})"
        seen[key] = number
    # Check shipped inventory labels directly, before German fallback can hide omissions.
    inventory_keys = {k for k in reference_keys if not k.startswith("usage_")}
    assert inventory_keys <= seen.keys(), (language, inventory_keys - seen.keys())
    translations = load_translations(language)
    assert set(translations) == reference_keys, language
    assert translations["language_name"]
assert normalize_language("de-CH") == "de-ch"
assert normalize_language("es-MX") == "es"
assert normalize_language("ar-SA") == "ar"
assert normalize_language("unknown") == "de"
print("All translation language tests passed.")

# Repeated lookups reuse parsing; editing an override invalidates its cache.
import tempfile
from translation import load_language_file, _load_language_file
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
