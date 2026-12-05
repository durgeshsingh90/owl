"""Compare two versions of a service's JSON, value by value.

Every value has a path such as environments.mtf.ksc.app_ip. A list of plain values (IPs, names)
is compared as a set, path ending in [], so reordering it is not a change; a list of objects is
compared item by item, path ending in [n].
"""

import json


def _scalar(value):
    return not isinstance(value, (dict, list))


def flatten(value, prefix=""):
    """Yield (path, value-as-text) for every leaf."""
    if isinstance(value, dict):
        if not value and prefix:
            yield prefix, "{}"
        for key in value:
            yield from flatten(value[key], f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, list):
        if not value and prefix:
            yield prefix, "[]"
        elif all(_scalar(v) for v in value):
            for v in value:
                yield f"{prefix}[]", text(v)
        else:
            for i, v in enumerate(value):
                yield from flatten(v, f"{prefix}[{i}]")
    else:
        yield prefix, text(value)


def text(value):
    return value if isinstance(value, str) else json.dumps(value)


def compare(old, new):
    """Changes from old to new: added, removed and changed values, in the new file's order."""
    before, after = {}, {}
    for path, value in flatten(old):
        before.setdefault(path, []).append(value)
    for path, value in flatten(new):
        after.setdefault(path, []).append(value)
    changes = []
    for path in list(after) + [p for p in before if p not in after]:
        old_values, new_values = before.get(path, []), after.get(path, [])
        if path.endswith("[]"):
            for v in new_values:
                if v not in old_values:
                    changes.append({"kind": "added", "path": path, "new": v})
            for v in old_values:
                if v not in new_values:
                    changes.append({"kind": "removed", "path": path, "old": v})
        elif not old_values:
            changes.append({"kind": "added", "path": path, "new": new_values[0]})
        elif not new_values:
            changes.append({"kind": "removed", "path": path, "old": old_values[0]})
        elif old_values[0] != new_values[0]:
            changes.append({"kind": "changed", "path": path, "old": old_values[0], "new": new_values[0]})
    return changes


def counts(changes):
    out = {"added": 0, "removed": 0, "changed": 0}
    for c in changes:
        out[c["kind"]] += 1
    return out
