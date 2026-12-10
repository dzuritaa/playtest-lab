"""Bounded display samples; raw event timelines/exports retain the full evidence."""

SAMPLE_LIMIT = 32


def record(counts, name, rows, row):
    counts[name] += 1
    if len(rows) < SAMPLE_LIMIT:
        rows.append(row)


def coverage(counts):
    return {
        name: {"received": count, "sampled": min(count, SAMPLE_LIMIT), "truncated": count > SAMPLE_LIMIT}
        for name, count in counts.items()
    }
