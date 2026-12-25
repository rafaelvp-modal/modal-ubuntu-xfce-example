"""Read and edit Valve's text KeyValues files (.vdf, .acf)."""
import os
import re
import shutil


def parse(text):
    """Nested dicts of strings. Escapes are kept as written, so dump() gives them back."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    root, stack, cur, key = {}, [], None, None
    cur = root
    for s, brace in tokens:
        if brace == "{":
            new = {}
            cur[key] = new
            stack.append(cur)
            cur, key = new, None
        elif brace == "}":
            cur = stack.pop()
        elif key is None:
            key = s
        else:
            cur[key] = s
            key = None
    return root


def dump(d, depth=0):
    out = []
    tab = "\t" * depth
    for k, v in d.items():
        if isinstance(v, dict):
            out.append(f'{tab}"{k}"\n{tab}{{\n{dump(v, depth + 1)}{tab}}}\n')
        else:
            out.append(f'{tab}"{k}"\t\t"{v}"\n')
    return "".join(out)


def set_value(path, keypath, value):
    """Set KEY/PATH/... in a file, creating missing keys. Keys match in any case
    (Steam mixes "Steam" and "steam"). Edit only while Steam is stopped: it
    rewrites these files on exit."""
    with open(path, encoding="utf-8") as f:
        data = parse(f.read())
    cur = data
    parts = keypath.split("/")
    for p in parts[:-1]:
        match = next((k for k in cur if k.lower() == p.lower() and isinstance(cur[k], dict)), None)
        if match is None:
            cur[p] = {}
            match = p
        cur = cur[match]
    last = next((k for k in cur if k.lower() == parts[-1].lower()), parts[-1])
    cur[last] = value
    # Swap the new file in whole: a half-written config.vdf would lose the Steam login.
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(dump(data))
    shutil.copymode(path, tmp)
    os.replace(tmp, path)
    print(f"{path}: {keypath} = {value}")
