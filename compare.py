import re
import os
import sys
import ast
import unicodedata

# ---------------- CONFIG ----------------
UNTRANSLATED_FILE = "english.txt"
TRANSLATED_FILE = "translations.txt"
OUTPUT_FILE = "compared_output.txt"
# ----------------------------------------

QUOTE_PATTERN = re.compile(r'"((?:\\.|[^"\\])*)"')


def read_lines(path):
    if not os.path.exists(path):
        print(f"ERROR: {path} not found.")
        sys.exit(1)

    with open(path, "r", encoding="utf-8") as f:
        return f.readlines()


def _find_add_start(line):
    return re.search(r'\badd\s*\(', line)


def _find_first_argument_end(line):
    """Find the comma separating add(...) arguments, ignoring nested commas."""
    add_match = _find_add_start(line)
    if not add_match:
        return None

    depth = 1
    in_string = False
    escaped = False

    for pos in range(add_match.end(), len(line)):
        char = line[pos]

        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
        elif char == ',' and depth == 1:
            return pos
        elif depth == 0:
            return None

    return None


def _decode_string(value):
    """Decode Java-style string escapes while preserving UTF-8 characters."""
    try:
        return ast.literal_eval('"' + value + '"')
    except (SyntaxError, ValueError):
        return value.replace(r'\"', '"').replace(r'\\', '\\')


def get_line_id(line):
    """
    Return the stable identifier for an add(...) entry.

    Supports:
      add(ModItems.CARS.get("internal_id").get(), "Text");
      add("translation.key", "Text");
    """
    comma_pos = _find_first_argument_end(line)
    add_match = _find_add_start(line)

    if comma_pos is None or add_match is None:
        return None

    first_arg = line[add_match.end():comma_pos].strip()
    if not first_arg:
        return None

    if first_arg.startswith('"'):
        match = QUOTE_PATTERN.match(first_arg)
        if match:
            return _decode_string(match.group(1)).strip()
        return None

    registry_match = re.search(
        r'\.get\s*\(\s*"((?:\\.|[^"\\])*)"\s*\)',
        first_arg
    )
    if registry_match:
        return _decode_string(registry_match.group(1)).strip()

    return re.sub(r'\s+', '', first_arg)


def get_translation_match(line):
    """Return the regex match for the quoted second add(...) argument."""
    comma_pos = _find_first_argument_end(line)
    if comma_pos is None:
        return None

    return QUOTE_PATTERN.search(line, comma_pos + 1)


def get_translation(line):
    match = get_translation_match(line)
    if not match:
        return None
    return _decode_string(match.group(1))


def replace_translation(line, new_text):
    """Replace only the second argument's string, preserving the full entry."""
    match = get_translation_match(line)
    if not match:
        return line.rstrip("\r\n")

    escaped = new_text.replace("\\", "\\\\").replace('"', '\\"')
    return (
        line[:match.start()]
        + '"'
        + escaped
        + '"'
        + line[match.end():]
    ).rstrip("\r\n")


def build_entry_map(lines):
    """Build ID -> set of distinct translation strings."""
    entries = {}

    for line in lines:
        line_id = get_line_id(line)
        translation = get_translation(line)

        if line_id and translation is not None:
            entries.setdefault(line_id, set()).add(translation)

    return entries


def build_line_map(lines):
    """Build ID -> first complete add(...) line for output."""
    result = {}

    for line in lines:
        line_id = get_line_id(line)
        if line_id and get_translation(line) is not None:
            result.setdefault(line_id, line.rstrip("\r\n"))

    return result


def normalize_compounds(text):
    """Ignore case and whitespace when finding possible compound variants."""
    text = unicodedata.normalize("NFC", text).casefold()
    return re.sub(r'\s+', '', text)


def build_compound_groups(entries):
    """
    Group translation variants that differ only by whitespace or case.
    Each group maps spelling -> set of translation IDs.
    """
    groups = {}

    for line_id, translations in entries.items():
        for translation in translations:
            normalized = normalize_compounds(translation)
            if normalized:
                groups.setdefault(normalized, {}).setdefault(
                    translation, set()
                ).add(line_id)

    return [
        (normalized, variants)
        for normalized, variants in sorted(groups.items())
        if len(variants) > 1
    ]


def ask_user_choice(line_id, original, options):
    print("\n" + "=" * 70)
    print("TRANSLATION CONFLICT")
    print("=" * 70)
    print("ID:")
    print(f"  {line_id}")
    print()
    print("ORIGINAL:")
    print(f'  "{original}"')
    print()
    print("CONFLICTING TRANSLATIONS:")

    for i, option in enumerate(options, start=1):
        print(f'  {i}) "{option}"')

    print()
    print("Choose the translation to keep.")
    print("Enter the number and press ENTER.")
    print()

    while True:
        choice = input("> ").strip()

        if choice.isdigit():
            choice = int(choice)
            if 1 <= choice <= len(options):
                return options[choice - 1]

        print("Invalid choice. Try again.")


def review_compound_group(variants, english_entries):
    print("\n" + "=" * 70)
    print("POSSIBLE COMPOUND WORD INCONSISTENCY")
    print("=" * 70)
    print("These translations differ in spacing or capitalization,")
    print("but become identical when normalized.")
    print()

    ordered_variants = sorted(variants, key=lambda value: value.casefold())

    for index, variant in enumerate(ordered_variants, start=1):
        ids = sorted(variants[variant])
        print(f'{index}) "{variant}" ({len(ids)} entries)')

        for line_id in ids:
            originals = sorted(english_entries.get(line_id, {"Unknown"}))
            for original in originals:
                print(f'   {line_id} | English: "{original}"')

    print()
    print("Choose the spelling to apply to every listed translation ID.")
    print("Enter a number, or press ENTER to skip this group.")
    print("Enter Q to stop reviewing.")
    print()

    while True:
        choice = input("> ").strip()

        if not choice:
            return None
        if choice.casefold() == "q":
            return "QUIT"
        if choice.isdigit():
            choice = int(choice)
            if 1 <= choice <= len(ordered_variants):
                return ordered_variants[choice - 1]

        print("Invalid choice. Try again.")


def write_resolved_entries(resolved, translated_line_map):
    """
    Write complete add(...) entries, not ID -> text mappings.
    Each output line retains its original translation ID and structure.
    """
    with open(OUTPUT_FILE, "w", encoding="utf-8", newline="\n") as f:
        for line_id in sorted(resolved):
            source_line = translated_line_map.get(line_id)
            if source_line is None:
                continue

            corrected_line = replace_translation(
                source_line,
                resolved[line_id]
            )
            f.write(corrected_line + "\n")


def main():
    untranslated_lines = read_lines(UNTRANSLATED_FILE)
    translated_lines = read_lines(TRANSLATED_FILE)

    untranslated_entries = build_entry_map(untranslated_lines)
    translated_entries = build_entry_map(translated_lines)
    translated_line_map = build_line_map(translated_lines)

    print(f"Loaded {len(untranslated_entries)} untranslated entries.")
    print(f"Loaded {len(translated_entries)} translated entries.")

    common_ids = set(untranslated_entries) & set(translated_entries)
    print(f"Found {len(common_ids)} matching entries.")

    resolved = {}

    # Resolve exact duplicate-ID translation conflicts.
    conflicts = []
    for line_id in sorted(common_ids):
        options = sorted(translated_entries[line_id])
        if len(options) > 1:
            for original in sorted(untranslated_entries[line_id]):
                conflicts.append((line_id, original, options))

    if conflicts:
        print()
        print(f"Found {len(conflicts)} conflicting entries.")

        for line_id, original, options in conflicts:
            resolved[line_id] = ask_user_choice(
                line_id,
                original,
                options
            )
    else:
        print()
        print("No exact ID conflicts found.")

    # Review likely compound-word spelling differences.
    compound_groups = build_compound_groups(translated_entries)
    print()
    print(
        f"Found {len(compound_groups)} possible compound-word "
        "inconsistencies."
    )

    for index, (normalized, variants) in enumerate(
        compound_groups, start=1
    ):
        print()
        print(
            f"Reviewing compound-word group "
            f"{index} / {len(compound_groups)}"
        )

        chosen = review_compound_group(
            variants,
            untranslated_entries
        )

        if chosen == "QUIT":
            print("Stopped compound-word review.")
            break

        if chosen is None:
            continue

        # Apply the chosen spelling to each translation ID in this group.
        for ids in variants.values():
            for line_id in ids:
                resolved[line_id] = chosen

    if not resolved:
        print()
        print("No entries were resolved. Nothing was written.")
        return

    write_resolved_entries(resolved, translated_line_map)

    print()
    print("=" * 70)
    print("Comparison complete.")
    print(f"Corrected add(...) entries written to {OUTPUT_FILE}")
    print(f"Resolved translation IDs: {len(resolved)}")
    print("=" * 70)


if __name__ == "__main__":
    main()
