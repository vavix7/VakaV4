import re
from dataclasses import dataclass


@dataclass
class ActivityEntry:
    nick: str
    player_id: str
    activity: int


def clean_number(value: str) -> int:
    value = value.strip()

    value = (
        value
        .replace(" ", "")
        .replace("\u00a0", "")
        .replace(".", "")
        .replace(",", "")
    )

    return int(value)


def parse_standard_line(line: str):
    pattern = re.compile(
        r"^\s*"
        r"(?:ник\s+)?"
        r"(.+?)"
        r"\s+ID\s+(\d+)"
        r"\s+активность\s+([\d\s.,]+)"
        r"\s*$",
        re.IGNORECASE
    )

    match = pattern.match(line)

    if not match:
        return None

    nick = match.group(1).strip()
    player_id = match.group(2).strip()
    activity = clean_number(match.group(3))

    return ActivityEntry(
        nick=nick,
        player_id=player_id,
        activity=activity
    )


def parse_pipe_line(line: str):
    parts = [
        x.strip()
        for x in line.split("|")
    ]

    if len(parts) != 3:
        return None

    nick = parts[0]

    player_id_match = re.search(
        r"\d+",
        parts[1]
    )

    activity_match = re.search(
        r"[\d\s.,]+",
        parts[2]
    )

    if not player_id_match or not activity_match:
        return None

    return ActivityEntry(
        nick=nick,
        player_id=player_id_match.group(),
        activity=clean_number(
            activity_match.group()
        )
    )


def parse_simple_line(line: str):
    pattern = re.compile(
        r"^\s*(.+?)\s+(\d{4,})\s+([\d\s.,]+)\s*$"
    )

    match = pattern.match(line)

    if not match:
        return None

    nick = match.group(1).strip()
    player_id = match.group(2).strip()
    activity = clean_number(
        match.group(3)
    )

    return ActivityEntry(
        nick=nick,
        player_id=player_id,
        activity=activity
    )


def parse_activity_text(
    text: str
) -> tuple[list[ActivityEntry], list[str]]:

    entries = []
    errors = []

    seen_ids = set()

    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip()
    ]

    for line_number, line in enumerate(
        lines,
        start=1
    ):

        entry = None

        try:
            entry = parse_standard_line(line)

            if entry is None:
                entry = parse_pipe_line(line)

            if entry is None:
                entry = parse_simple_line(line)

        except ValueError:
            errors.append(
                f"Строка {line_number}: "
                f"неверное число активности."
            )
            continue

        if entry is None:
            errors.append(
                f"Строка {line_number} "
                f"не распознана."
            )
            continue

        if not entry.nick:
            errors.append(
                f"Строка {line_number}: "
                f"пустой ник."
            )
            continue

        if entry.activity < 0:
            errors.append(
                f"Строка {line_number}: "
                f"отрицательная активность."
            )
            continue

        if entry.player_id in seen_ids:
            errors.append(
                f"Строка {line_number}: "
                f"ID {entry.player_id} "
                f"повторяется."
            )
            continue

        seen_ids.add(entry.player_id)

        entries.append(entry)

    return entries, errors


def total_activity(
    entries: list[ActivityEntry]
) -> int:
    return sum(
        entry.activity
        for entry in entries
    )


def format_number(number: int) -> str:
    return f"{number:,}".replace(
        ",",
        " "
    )