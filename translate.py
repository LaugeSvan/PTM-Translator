import sys
import re
import os
import time
import ast

# --- Platform-specific imports for immediate key reading ---
if os.name == "nt":
    import msvcrt
else:
    import tty
    import termios


# --- Config ---
INPUT_FILE = "missing_translations.txt"
OUTPUT_FILE = "done.txt"


# Matches a quoted Java/string literal.
QUOTE_PATTERN = re.compile(r'"((?:\\.|[^"\\])*)"')


def clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def _find_first_argument_end(line):
    """
    Return the position of the first comma separating add() arguments.
    Commas inside nested calls and quoted strings are ignored.
    """
    add_match = re.search(r'\badd\s*\(', line)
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

    return None


def _decode_java_string(value):
    """Decode a quoted Java-style string, falling back to its raw contents."""
    try:
        return ast.literal_eval('"' + value + '"')
    except (SyntaxError, ValueError):
        return value.replace(r'\"', '"').replace(r'\\', '\\')


def get_line_id(line):
    """
    Return the stable identifier of an add(...) entry.

    Supports nested registry identifiers such as:
        add(ModItems.CLASSIC_CARS.get("ptm1_car_convertible_black").get(), "Text");

    And ordinary translation keys such as:
        add("translation.key", "Text");
    """
    comma_pos = _find_first_argument_end(line)
    if comma_pos is None:
        return None

    add_match = re.search(r'\badd\s*\(', line)
    first_arg = line[add_match.end():comma_pos].strip()

    if not first_arg:
        return None

    # Ordinary add("translation.key", "Text") entry.
    if first_arg.startswith('"'):
        match = QUOTE_PATTERN.match(first_arg)
        if match:
            return _decode_java_string(match.group(1)).strip()
        return None

    # Nested registry entry: preserve the internal registry identifier,
    # not the surrounding Java expression.
    registry_match = re.search(
        r'\.get\s*\(\s*"((?:\\.|[^"\\])*)"\s*\)',
        first_arg
    )
    if registry_match:
        return _decode_java_string(registry_match.group(1)).strip()

    # Fallback for non-string first arguments without an internal get("id").
    return re.sub(r'\s+', '', first_arg)


def get_translation_match(line):
    """
    Return the regex match for the actual second-argument translation text.
    The returned match positions refer to the original line.
    """
    comma_pos = _find_first_argument_end(line)
    if comma_pos is None:
        return None

    match = QUOTE_PATTERN.search(line, comma_pos + 1)
    if not match:
        return None

    return match


def _decoded_translation(match):
    return _decode_java_string(match.group(1))


def read_key():
    """Cross-platform single key read."""
    if os.name == "nt":
        ch = msvcrt.getwch()

        if ch in ("\x00", "\xe0"):
            return f"special_{msvcrt.getwch()}"

        return ch

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)

    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)

        if ch == "\x1b":
            seq = sys.stdin.read(2)
            return f"special_{seq}"

        return ch

    finally:
        termios.tcsetattr(
            fd,
            termios.TCSADRAIN,
            old_settings
        )


def get_user_input(
    current_line,
    old_text,
    current_idx,
    total_count
):
    """Interactive CLI for entering translation text."""
    clear_screen()

    match = get_translation_match(current_line)

    if match:
        start_idx = match.start()
        end_idx = match.end()

        prefix = current_line[:start_idx].rstrip(", ")
        suffix = current_line[end_idx:].strip()

        code_preview = f"{prefix}{suffix}"
    else:
        code_preview = current_line.strip()

    print("-" * 60)
    print(
        f" PROGRESS: Source line {current_idx + 1} / {total_count}"
    )
    print("-" * 60)
    print(f" {code_preview}")
    print(f' "{old_text}"')
    print("-" * 60)
    print(
        " [ENTER] -> Keep original"
        " | [TAB] -> Skip"
        " | [CTRL+C] -> Exit"
    )
    print("-" * 60)

    sys.stdout.write(" ")
    sys.stdout.flush()

    new_text = ""

    while True:
        key = read_key()

        # TAB = skip
        if key == "\t":
            print("\n[SKIPPED]")
            return None

        # ENTER = accept
        elif key in ("\r", "\n"):
            print()
            return new_text

        # CTRL+C
        elif key == "\x03":
            raise KeyboardInterrupt

        # Backspace
        elif key in ("\x08", "\x7f"):
            if new_text:
                new_text = new_text[:-1]
                sys.stdout.write("\b \b")
                sys.stdout.flush()

        # Arrow keys etc.
        elif key.startswith("special_"):
            continue

        # Normal printable character
        elif len(key) == 1 and ord(key) >= 32:
            new_text += key
            sys.stdout.write(key)
            sys.stdout.flush()


def replace_translation(line, match, new_text):
    """Replace only the translation text, preserving everything else."""
    escaped_text = new_text.replace("\\", "\\\\").replace('"', '\\"')
    return (
        line[:match.start()]
        + '"'
        + escaped_text
        + '"'
        + line[match.end():]
    )


def load_completed_ids():
    """
    Read done.txt and collect every ID that has already been processed.
    This means done.txt can be reordered or have entries deleted.
    """
    completed_ids = set()

    if not os.path.exists(OUTPUT_FILE):
        return completed_ids

    with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line_id = get_line_id(line)
            if line_id:
                completed_ids.add(line_id)

    return completed_ids


def load_translation_map(source_lines):
    """
    Load reusable translations from done.txt by matching each completed
    entry's stable ID to its original source line.

    This preserves the original English text as the lookup key even though
    done.txt contains the Danish translation.
    """
    translation_map = {}

    if not os.path.exists(OUTPUT_FILE):
        return translation_map

    source_by_id = {}
    for source_line in source_lines:
        source_id = get_line_id(source_line)
        source_match = get_translation_match(source_line)
        if source_id and source_match:
            source_by_id[source_id] = _decoded_translation(source_match)

    with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line_id = get_line_id(line)
            translated_match = get_translation_match(line)

            if not line_id or not translated_match:
                continue

            original_text = source_by_id.get(line_id)
            translated_text = _decoded_translation(translated_match)

            if original_text and translated_text:
                translation_map[original_text] = translated_text

    return translation_map


def main():
    if not os.path.exists(INPUT_FILE):
        print(f"ERROR: {INPUT_FILE} not found.")
        sys.exit(1)

    # Read source file
    with open(INPUT_FILE, "r", encoding="utf-8") as f:
        all_lines = f.readlines()

    total_lines = len(all_lines)

    # Load everything already processed
    completed_ids = load_completed_ids()

    # Load previous translations
    auto_fill_map = load_translation_map(all_lines)

    print(f"Loaded {total_lines} source lines.")
    print(f"Found {len(completed_ids)} already completed entries.")

    remaining = 0

    for line in all_lines:
        line_id = get_line_id(line)
        if line_id and line_id not in completed_ids:
            remaining += 1

    print(f"{remaining} entries remaining.")

    if remaining == 0:
        print("All lines already processed.")
        return

    print()
    print("Press any key to start...")

    read_key()

    out_f = None

    try:
        out_f = open(
            OUTPUT_FILE,
            "a",
            encoding="utf-8"
        )

        processed_this_run = 0

        for i, raw_line in enumerate(all_lines):
            line = raw_line.rstrip("\r\n")

            # Get ID
            line_id = get_line_id(line)

            # If this isn't a valid add(...) line, preserve existing behavior.
            if not line_id:
                continue

            # Already present in done.txt
            if line_id in completed_ids:
                continue

            # Find translation text
            match = get_translation_match(line)

            if not match:
                print(
                    f"\nWARNING: Could not find translation "
                    f"for line {i + 1}:"
                )
                print(line)

                out_f.write(line + "\n")
                out_f.flush()

                completed_ids.add(line_id)
                continue

            old_text = _decoded_translation(match)

            # Automatic translation reuse
            if old_text in auto_fill_map:
                updated = replace_translation(
                    line,
                    match,
                    auto_fill_map[old_text]
                )

                out_f.write(updated + "\n")
                out_f.flush()

                completed_ids.add(line_id)
                processed_this_run += 1
                continue

            # Ask user
            new_text = get_user_input(
                line,
                old_text,
                i,
                total_lines
            )

            if new_text is None:
                # User pressed TAB. Do NOT mark this as completed.
                continue

            if new_text.strip() == "":
                final_line = line
            else:
                final_line = replace_translation(
                    line,
                    match,
                    new_text
                )
                auto_fill_map[old_text] = new_text

            # Write result
            out_f.write(final_line + "\n")
            out_f.flush()

            # Mark this ID as completed
            completed_ids.add(line_id)
            processed_this_run += 1

            time.sleep(0.05)

        out_f.close()

        print()
        print(
            f"Processed {processed_this_run} new entries."
        )
        print(
            f"Results are in {OUTPUT_FILE}"
        )

    except KeyboardInterrupt:
        if out_f:
            out_f.close()

        print()
        print()
        print("Progress saved. Exiting...")

    finally:
        if out_f and not out_f.closed:
            out_f.close()


if __name__ == "__main__":
    main()
